"""Dated items for one traveller, derived from the trip data. This is the same derivation the app runs on the phone:
same ids, instants, titles and details, so what the phone shows and what the job sends cannot disagree.
A test compares the two item for item. Change one, change the other."""
import datetime
import re

WD = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
_ISO = re.compile(r"^(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d)(?::(\d\d))?([+-])(\d\d):(\d\d)$")


def t_at(text):
    """'2026-01-02T10:30:00+07:00' -> milliseconds since 1970, or None."""
    m = _ISO.match(text or "")
    if not m:
        return None
    naive = datetime.datetime(int(m[1]), int(m[2]), int(m[3]), int(m[4]), int(m[5]), int(m[6] or 0), tzinfo=datetime.timezone.utc)
    return int(naive.timestamp() * 1000) - t_z(text) * 60000


def t_z(text):
    """Its offset from UTC, in minutes."""
    m = re.search(r"([+-])(\d\d):(\d\d)$", text or "")
    return (-1 if m[1] == "-" else 1) * (int(m[2]) * 60 + int(m[3])) if m else 0


def _clock(at, z):
    return datetime.datetime.fromtimestamp((at + z * 60000) / 1000, datetime.timezone.utc)


def hm(at, z):
    d = _clock(at, z)
    return "%02d:%02d" % (d.hour, d.minute)


def day_of(at, z):
    d = _clock(at, z)
    return WD[(d.weekday() + 1) % 7] + " " + str(d.day)


def z_name(trip, z):
    return ((trip.get("tz") or {}).get("names") or {}).get(str(z), "")


def hmz(trip, at, z):
    name = z_name(trip, z)
    return hm(at, z) + (" " + name if name else "")


def when(trip, at, z):
    d = _clock(at, z)
    return day_of(at, z) + " " + MON[d.month - 1] + ", " + hmz(trip, at, z)


def port_say(p):
    return p["city"] + (" " + p["term"] if p.get("say") and p.get("term") else "")


def port_at(p):
    return (p.get("airport") or p["city"]) + (" " + p["term"] if p.get("term") else " airport")


def port_land(p):
    return "at " + p["airport"] + ", Terminal " + p["term"][1:] if p.get("airport") and p.get("term") else "in " + p["city"]


def ticket(f, w):
    """Where a tap goes. The job's copy of the trip has no booking codes, so it names the flight and the app finds the ticket."""
    if f["al"] == "VN":
        return "vn"
    code = (f.get("pnr") or {}).get(w)
    return "vj-" + code if code else "f:" + f["id"]


def items(trip, w, have=None, times=None):
    """Every dated item for traveller w, in order: dicts with id, at (ms), z (minutes), kind, title, detail, go.
    have: travellers who already have an arrival card. times: {flight id: (dep ms, arr ms)} to use instead of the ticket."""
    out = []
    rules = trip.get("rules") or {}
    have = have or {}
    times = times or {}

    def add(o):
        if o["at"] is not None:
            out.append(o)

    for f in trip.get("flights") or []:
        if w not in f["who"]:
            continue
        dep, arr = times.get(f["id"], (t_at(f["dep"]), t_at(f["arr"])))
        zd = t_z(f["dep"])
        r = rules.get(f["al"]) or {}
        side = "intl" if f.get("intl") else "dom"
        tk = ticket(f, w)
        pnr = (f.get("pnr") or {}).get(w, "")
        if r.get("webOpen"):
            x = (r.get("webClose") or {}).get(side)
            add({"id": f["id"] + ".web", "at": dep - r["webOpen"] * 60000, "z": zd, "kind": "web", "title": "Online check-in opens for " + f["no"],
                 "detail": ("Booking " + pnr + ". " if pnr else "") + ("Closes %d minutes before take-off." % x if x else "On the airline’s website or app.")
                           + (" " + f["webNote"] if f.get("webNote") else ""), "go": tk})
        if (r.get("deskOpen") or {}).get(side):
            x = (r.get("deskClose") or {}).get(side)
            add({"id": f["id"] + ".desk", "at": dep - r["deskOpen"][side] * 60000, "z": zd, "kind": "desk", "title": "Be at " + port_at(f["from"]) + " for " + f["no"],
                 "detail": "Counters close at " + hmz(trip, dep - x * 60000, zd) + "." if x else "", "go": tk})
        add({"id": f["id"] + ".leave", "at": dep, "z": zd, "kind": "leave", "title": f["no"] + " leaves " + port_say(f["from"]) + " for " + f["to"]["city"],
             "detail": when(trip, dep, zd), "go": tk})
        if f.get("intl"):
            entry = any(e.get("flight") == f["id"] for e in trip.get("entry") or [])
            add({"id": f["id"] + ".land", "at": arr, "z": t_z(f["arr"]), "kind": "land", "title": "You land " + port_land(f["to"]),
                 "detail": when(trip, arr, t_z(f["arr"])), "go": "dac" if entry else tk})
    if rules.get("dac"):
        by_id = {f["id"]: f for f in trip.get("flights") or []}
        for e in trip.get("entry") or []:
            if w not in e["who"] or have.get(w):
                continue
            f = by_id.get(e.get("flight"))
            land = times[f["id"]][1] if f and f["id"] in times else t_at(e["at"])
            z = t_z(f["dep"]) if f else t_z(e["at"])
            out.append({"id": "dac.open", "at": land - rules["dac"]["open"] * 60000, "z": z, "kind": "dac", "title": "Arrival card form opens",
                        "detail": "Free. Add the QR code under Papers.", "go": "dac", "land": land})
            for m in rules["dac"].get("nag") or []:
                out.append({"id": "dac.%d" % m, "at": land - m * 60000, "z": z, "kind": "dac", "title": "Arrival card still to add",
                            "detail": "You land in %d hours." % int(m / 60 + 0.5), "go": "dac", "land": land})
    for s in trip.get("stays") or []:
        if w not in s["who"]:
            continue
        if s.get("in"):
            add({"id": "stay." + s["id"] + ".in", "at": t_at(s["in"]), "z": t_z(s["in"]), "kind": "in", "title": "Check-in opens at " + s["say"], "detail": s["addr"], "go": "stay-" + s["id"]})
        if s.get("out"):
            o, oz = t_at(s["out"]), t_z(s["out"])
            gone = False
            for f in trip.get("flights") or []:
                d = times.get(f["id"], (t_at(f["dep"]), 0))[0]
                if w in f["who"] and d < o and day_of(d, t_z(f["dep"])) == day_of(o, oz):
                    gone = True
            if not gone:
                add({"id": "stay." + s["id"] + ".out", "at": o, "z": oz, "kind": "out", "title": "Check out of " + s["say"], "detail": s["addr"], "go": "stay-" + s["id"]})
    for o in trip.get("other") or []:
        if w in o["who"]:
            add({"id": o["id"], "at": t_at(o["at"]), "z": t_z(o["at"]), "kind": "other", "title": o["title"], "detail": o.get("detail") or "", "go": o.get("go") or ""})
    out.sort(key=lambda it: (it["at"], it["id"]))
    return out


# Which items become a notification, in which group of switches, and how long before the moment itself.
# Lead is in minutes. An item that is only a fact about the day (a flight leaving, a landing) is not pushed.
PUSH = {
    "web": {"cat": "remind", "lead": 0},
    "desk": {"cat": "remind", "lead": 0, "urgent": True, "grace": 60},
    "dac": {"cat": "dac", "lead": 0},
    "in": {"cat": "stay", "lead": 0},
    "out": {"cat": "stay", "lead": 120},
    "other": {"cat": "stay", "lead": 180},
}


def notices(trip, w, have=None, times=None):
    """The items worth a notification for traveller w: id, at (ms, when to send), cat, title, body, go, urgent, grace (minutes),
    until (ms after which it is pointless), count (the body counts hours to `until`, so it is written when it is sent)."""
    out = []
    for it in items(trip, w, have, times):
        how = PUSH.get(it["kind"])
        if not how:
            continue
        title, body = it["title"], it["detail"]
        if it["kind"] == "out":
            title, body = it["title"] + " by " + hmz(trip, it["at"], it["z"]), ""
        elif it["kind"] == "other":
            body = (when(trip, it["at"], it["z"]) + ". " + it["detail"]).strip()
        out.append({"id": it["id"] + "|" + w, "who": w, "at": it["at"] - how["lead"] * 60000, "cat": how["cat"], "title": title, "body": body,
                    "go": it["go"], "urgent": bool(how.get("urgent")), "grace": how.get("grace", 180), "until": it.get("land"),
                    "count": it["kind"] == "dac" and it["id"] != "dac.open"})
    return out
