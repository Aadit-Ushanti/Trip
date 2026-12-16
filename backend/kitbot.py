"""The scheduled job.

Each run it opens the sealed plan, the phones that asked for notifications and its own notes from the store folder;
asks the flight-data service about the flights that are due a check; works out which notices are due; sends them;
and writes back sealed flight status, the notices list and its notes.

Whatever this prints is public. It prints fixed words only: no name, place, time, count, address or key."""
import json
import os
import sys
import time
import urllib.parse

import push
import rules
import vault
import watch
from providers import Flights

QUIET_FROM, QUIET_TO = 22 * 60 + 30, 7 * 60      # local minutes of the day: only urgent notices between these
KEEP = 150                                       # notices kept in the list the app shows
LOOK = 8 * 60                                    # a run may wait this many seconds for something about to fall due
TEST_FOR = 3600                                  # a test request older than this is ignored
AFTER = 24 * 3600                                # the job has nothing left to do this long after the last flight lands
CATS = ("flight", "remind", "dac", "stay", "group")


def zone_of(trip, who, at):
    """Minutes from UTC of the clock this traveller lives by at second `at`: home until their first flight abroad leaves,
    then wherever their latest flight across a border lands."""
    z = (trip.get("tz") or {}).get("home", 0)
    hops = sorted((rules.t_at(f["dep"]), rules.t_z(f["arr"])) for f in trip.get("flights") or []
                  if who in f["who"] and f.get("intl") and rules.t_at(f["dep"]) is not None)
    for dep, arrives_in in hops:
        if at * 1000 >= dep:
            z = arrives_in
    return z


def quiet_end(at, z):
    """If second `at` falls in the quiet hours of a clock z minutes from UTC, the second they end. Otherwise `at`."""
    into_day = (at + z * 60) % 86400
    midnight = at - into_day
    if into_day >= QUIET_FROM * 60:
        return midnight + 86400 + QUIET_TO * 60
    if into_day < QUIET_TO * 60:
        return midnight + QUIET_TO * 60
    return at


def load_phones(key, folder, people):
    """The sealed records phones left when notifications were turned on: {file name: record}. Anything malformed is skipped."""
    out = {}
    if not os.path.isdir(folder):
        return out
    for name in sorted(os.listdir(folder)):
        if not name.endswith(".bin"):
            continue
        rec = vault.read(key, os.path.join(folder, name))
        if not isinstance(rec, dict) or rec.get("who") not in people:
            continue
        keys = rec.get("keys")
        if not isinstance(rec.get("endpoint"), str) or not isinstance(keys, dict) or not isinstance(keys.get("p256dh"), str) or not isinstance(keys.get("auth"), str):
            continue
        if not isinstance(rec.get("cats"), dict):
            rec["cats"] = {}
        out[name] = rec
    return out


def run(store, secrets, flight_key="", now=None, post=None, fetch=None, sleep=time.sleep, say=print, hosts=push.HOSTS):
    key = vault.key_from(secrets["svc"])
    vapid = {"private": secrets["vapid_private"], "public": secrets["vapid_public"], "subject": secrets["vapid_subject"]}
    side = os.path.join(store, "b")
    plan = vault.read(key, os.path.join(side, "plan.bin"))
    if not isinstance(plan, dict) or not isinstance(plan.get("trip"), dict):
        say("no plan to work from")
        return {"plan": False}
    trip = plan["trip"]
    site = plan.get("site") or ""
    people = [p["k"] for p in trip.get("people") or []]
    state = vault.read(key, os.path.join(side, "state.bin"))
    state = state if isinstance(state, dict) else {}
    for part in ("sent", "legs", "tests", "tot"):
        if not isinstance(state.get(part), dict):
            state[part] = {}
    if not isinstance(state.get("out"), list):
        state["out"] = []
    feed = vault.read(key, os.path.join(side, "notices.bin"))
    listing = list(feed["list"]) if isinstance(feed, dict) and isinstance(feed.get("list"), list) else []
    phones = load_phones(key, os.path.join(store, "p"), people)
    shelf = os.path.join(store, "s")
    names = set(os.listdir(shelf)) if os.path.isdir(shelf) else set()
    have = {k: bool(v) and v in names for k, v in (plan.get("cards") or {}).items()}
    fixed = now is not None
    clock = [float(now) if fixed else time.time()]
    stats = {"plan": True, "phones": len(phones), "asked": 0, "calls": 0, "notices": 0, "pushes": 0, "failed": 0, "removed": 0, "waited": 0, "over": False}

    all_legs = watch.legs(trip)
    if all_legs and clock[0] > max(leg["arr"] for leg in all_legs) + AFTER:
        stats["over"] = True
        say("nothing left to do")
        return stats

    def deliver(n, only=None):
        """Put one notice in the list the app shows (unless it is for one phone only) and push it to the phones that want it."""
        if only is None:
            listing.insert(0, {"id": n["id"], "at": int(clock[0]), "who": n["who"], "cat": n["cat"], "title": n["title"], "body": n["body"], "go": n.get("go") or ""})
            stats["notices"] += 1
        go = n.get("go") or ""
        message = json.dumps({"web_push": 8030,
                              "notification": {"title": n["title"], "body": n["body"], "navigate": site + "#go-" + urllib.parse.quote(go, safe=":-."), "tag": n["id"], "lang": "en"},
                              "kit": {"id": n["id"], "go": go}}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        for name in sorted(phones):
            rec = phones.get(name)
            if rec is None or (only is not None and name != only):
                continue
            if only is None and (rec["who"] != n["who"] or rec["cats"].get(n["cat"]) is False):
                continue
            code = -1
            for attempt in range(2):                         # one more try when the push service could not be reached or was busy
                code = push.send(rec, message, vapid, ttl=n.get("ttl", 6 * 3600), urgency="high" if n.get("urgent") else "normal", replace=n["id"],
                                 post=post, now=clock[0], hosts=hosts)
                if code == -2 or 200 <= code < 500:
                    break
            if 200 <= code < 300:
                stats["pushes"] += 1
            elif code in (404, 410):                         # the browser dropped this subscription: forget it
                try:
                    os.remove(os.path.join(store, "p", name))
                except OSError:
                    pass
                phones.pop(name, None)
                stats["removed"] += 1
            else:
                stats["failed"] += 1

    # ---- flights: ask where a check is due, compare with the ticket, tell the travellers on board at once and the others when they are awake
    by_id = {f["id"]: f for f in trip.get("flights") or []}
    flight_key = flight_key or secrets.get("flight_key") or ""
    if flight_key:
        api = Flights(flight_key, fetch)
        boards, tables = {}, {}
        for leg in all_legs:
            st = state["legs"].setdefault(leg["key"], {})
            if not watch.due(clock[0], leg, st):
                continue
            stats["asked"] += 1
            events = []
            if watch.tier(clock[0], leg, st) == "table":
                if leg["no"] not in tables:                  # one question answers every date of the same flight number
                    tables[leg["no"]] = api.timetable(leg["no"])
                seen = watch.from_table(leg, tables[leg["no"]])
                if seen:
                    events = watch.judge_table(leg, st, seen)
            else:
                where = (leg["from"]["code"], leg["al"])
                if where not in boards:
                    boards[where] = api.board(*where)
                row = watch.from_board(leg, st, boards[where])
                if row is None and clock[0] >= watch.best(leg, st)[0] - 2 * watch.H:
                    flying = api.live(leg["no"])
                    row = watch.from_board(leg, st, [flying] if flying else [])
                if row:
                    events = watch.judge_board(leg, st, row, clock[0])
            st["chk"] = int(clock[0])                        # counted as asked even when the service had nothing, so the pace holds
            for kind, value, extra in events:
                for note in watch.say(trip, leg, kind, value, extra):
                    for who in note["who"]:
                        mine = [by_id[i] for i in leg["ids"] if who in by_id[i]["who"]]
                        one = {"id": "flt:" + leg["key"] + ":" + kind + ":" + str(value) + "|" + who, "who": who, "cat": note["cat"], "title": note["title"], "body": note["body"],
                               "go": rules.ticket(mine[0], who) if mine else "", "urgent": note["urgent"], "ttl": 12 * 3600 if note["urgent"] else 2 * 3600}
                        hold = clock[0] if who in leg["who"] else quiet_end(clock[0], zone_of(trip, who, clock[0]))
                        if hold <= clock[0]:
                            deliver(one)
                        else:
                            one["eff"] = int(hold)
                            state["out"].append(one)
        stats["calls"] = api.calls
    else:
        say("no flight-data key: flight checks skipped")

    # ---- reminders: the same items the app derives, moved with any change of schedule, held back at night
    times = {}
    for leg in all_legs:
        st = state["legs"].get(leg["key"]) or {}
        if st.get("sd"):
            for fid in leg["ids"]:
                times[fid] = (st["sd"] * 1000, (st.get("sa") or leg["arr"] + st["sd"] - leg["dep"]) * 1000)

    def waiting():
        found = []
        for who in people:
            for n in rules.notices(trip, who, have, times):
                if n["id"] in state["sent"]:
                    continue
                at = n["at"] / 1000.0
                eff = at if n["urgent"] else quiet_end(at, zone_of(trip, who, at))
                if n.get("until") and eff >= n["until"] / 1000.0:
                    continue                                 # no point once they have landed
                if n.get("count"):
                    hours = max(1, int((n["until"] / 1000.0 - eff) / 3600 + 0.5))
                    n["body"] = "You land in %d hour%s." % (hours, "" if hours == 1 else "s")
                found.append((eff, n))
        return found

    while True:
        held, state["out"] = state["out"], []
        for one in held:                                     # notices kept back for the morning
            if one.get("eff", 0) <= clock[0]:
                if clock[0] - one.get("eff", 0) < 12 * 3600:
                    deliver({k: v for k, v in one.items() if k != "eff"})
            else:
                state["out"].append(one)
        todo = waiting()
        for eff, n in sorted(todo, key=lambda x: (x[0], x[1]["id"])):
            if eff <= clock[0] < eff + n["grace"] * 60:
                state["sent"][n["id"]] = int(clock[0])
                deliver(n)
        soon = sorted([eff for eff, n in todo if clock[0] < eff] + [one["eff"] for one in state["out"]])
        if not soon or soon[0] > clock[0] + LOOK - stats["waited"]:
            break
        pause = soon[0] - clock[0]
        sleep(pause)
        stats["waited"] += pause
        clock[0] = clock[0] + pause if fixed else max(time.time(), soon[0])

    # ---- a phone asked for a test
    for name in sorted(phones):
        asked = phones[name].get("testAt") or 0
        if isinstance(asked, (int, float)) and asked > state["tests"].get(name, 0):
            state["tests"][name] = asked
            if 0 <= clock[0] - asked / 1000.0 < TEST_FOR:
                deliver({"id": "test:" + str(int(asked)), "who": phones[name]["who"], "cat": "test", "title": "Test from your trip kit",
                         "body": "Notifications reach this phone.", "urgent": True, "ttl": 600}, only=name)
    state["tests"] = {k: v for k, v in state["tests"].items() if k in phones}

    # ---- write back what changed
    wrote = 0
    listing = listing[:KEEP]
    if listing:
        wrote += vault.write(key, os.path.join(side, "notices.bin"), {"v": 1, "list": listing})
    view = {}
    for leg in all_legs:
        st = state["legs"].get(leg["key"]) or {}
        for fid in leg["ids"]:
            view[fid] = watch.status_of(leg, st, clock[0])
    steady = {fid: {k: v for k, v in one.items() if k != "chk"} for fid, one in view.items()}
    newest = max([one.get("chk", 0) for one in view.values()] or [0])
    if newest and (steady != state.get("shown") or newest - state.get("shown_at", 0) >= 3600):     # a change at once; "last checked" at most hourly
        state["shown"], state["shown_at"] = steady, newest
        wrote += vault.write(key, os.path.join(side, "status.bin"), {"v": 1, "legs": view})
    for name in ("calls", "notices", "pushes", "failed", "removed"):
        if stats[name]:
            state["tot"][name] = state["tot"].get(name, 0) + stats[name]
    wrote += vault.write(key, os.path.join(side, "state.bin"), state)
    stats["wrote"] = wrote
    say("run ok")
    return stats


NEEDED = ("svc", "vapid_private", "vapid_public", "vapid_subject")


def read_secrets(raw):
    """The settings from the text of the secret, forgiving what a phone's keyboard or a careless paste does to it: text around the
    braces, curly quotes, line breaks. Returns (settings, None) or (None, why): why names lengths and field names only, never a value."""
    text = raw.replace("\ufeff", "")
    for curly in "\u201c\u201d\u201e\u201f\u2033\u00ab\u00bb":
        text = text.replace(curly, '"')
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b <= a:
        word = "".join(ch for ch in text if ch.isalnum())    # the same settings written as one long word of digits and the letters a to f, which is easier to copy on a phone
        if len(word) >= 64 and all(ch in "0123456789abcdefABCDEF" for ch in word):
            try:
                inner = bytes.fromhex(word).decode("utf-8")
            except Exception:
                inner = ""
            if inner.startswith("{") and inner.endswith("}"):
                return read_secrets(inner)
            return None, "the long word is cut short or altered (%d characters; it has 630)" % len(word)
        return None, "it is not the long word from the file (%d characters; the word has 630)" % len(raw.strip())
    body = "".join(text[a:b + 1].split())                    # none of the values contains a space, so every space or line break is an accident
    try:
        got = json.loads(body)
    except Exception:
        return None, "the settings in it are not complete (%d characters)" % len(body)
    if not isinstance(got, dict):
        return None, "not the line from the file"
    missing = [name for name in NEEDED if not isinstance(got.get(name), str) or not got.get(name)]
    if missing:
        return None, "these parts are missing: " + ", ".join(missing)
    try:
        vault.key_from(got["svc"])
        if len(push.b64d(got["vapid_private"])) != 32 or len(push.b64d(got["vapid_public"])) != 65:
            raise ValueError("keys")
    except Exception:
        return None, "a key in it is cut short or altered"
    return got, None


def main(argv):
    store = argv[1] if len(argv) > 1 else "store"
    raw = os.environ.get("KIT_SECRETS") or ""
    if not raw.strip():
        print("waiting for its settings")                    # not a failure: the secret has not been added yet
        return 0
    secrets, why = read_secrets(raw)
    if secrets is None:
        print("the secret KIT_SECRETS is not usable: " + why)
        return 1
    try:
        stats = run(store, secrets, os.environ.get("FLIGHT_API_KEY") or "")
    except Exception as problem:                             # never the message: it could carry something private
        print("run failed:", type(problem).__name__)
        return 1
    flag = os.environ.get("GITHUB_OUTPUT")
    if flag and stats.get("over"):
        with open(flag, "a") as out:
            out.write("over=1\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
