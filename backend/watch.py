"""Watching flights: when to ask the flight-data service, what an answer means next to the ticket,
and what is worth telling people. No network and no clock in here: everything is passed in."""
import datetime

from rules import hm, hmz, port_at, port_say, t_at, t_z, when

H = 3600
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def legs(trip):
    """One entry per real flight. Travellers on separate bookings for the same departure are merged."""
    out = {}
    for f in trip.get("flights") or []:
        dep, arr = t_at(f.get("dep")), t_at(f.get("arr"))
        if dep is None or arr is None:
            continue
        key = f["no"] + "@" + f["dep"]
        leg = out.setdefault(key, {"key": key, "ids": [], "who": [], "no": f["no"], "al": f["al"], "from": f["from"], "to": f["to"],
                                   "dep_iso": f["dep"], "arr_iso": f["arr"], "dep": dep // 1000, "arr": arr // 1000, "intl": bool(f.get("intl"))})
        leg["ids"].append(f["id"])
        leg["who"] += [k for k in f["who"] if k not in leg["who"]]
    return sorted(out.values(), key=lambda l: (l["dep"], l["key"]))


def best(leg, st):
    """The departure and arrival to plan around: what the service last said, else the ticket."""
    return (st.get("ed") or st.get("sd") or leg["dep"]), (st.get("ea") or st.get("sa") or leg["arr"])


def gap(now, leg, st):
    """Seconds to leave between checks for this flight right now. None: stop watching it."""
    dep, arr = best(leg, st)
    if st.get("done") or now > max(arr, leg["arr"]) + 3 * H:
        return None
    if st.get("s") == "cancelled":
        return 6 * H
    h = (dep - now) / H
    if h > 72:
        return 24 * H
    if h > 24:
        return 12 * H
    if h > 10:
        return 6 * H
    if h > 3:
        return H
    if h > 0:
        return 15 * 60
    if st.get("s") not in ("active", "landed") and now < dep + 2 * H:
        return 15 * 60                                    # should have left and the service does not say it has
    return 30 * 60


def tier(now, leg, st):
    """'table' while only the published timetable can know anything, 'board' once the airport's own list covers it."""
    return "table" if (best(leg, st)[0] - now) / H > 10 else "board"


def due(now, leg, st):
    g = gap(now, leg, st)
    return g is not None and now - st.get("chk", 0) >= g - 45        # 45 s of slack so a run a moment early still counts


def _nearest(ticket, z, clock):
    """The instant closest to the ticket's that reads HH:MM on a clock z minutes from UTC."""
    try:
        hh, mm = int(clock[:2]), int(clock[3:5])
    except Exception:
        return None
    local = datetime.datetime.fromtimestamp(ticket + z * 60, datetime.timezone.utc)
    base = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
    options = [int((base + datetime.timedelta(days=d)).timestamp()) - z * 60 for d in (-1, 0, 1)]
    return min(options, key=lambda t: abs(t - ticket))


def from_table(leg, rows):
    """What the published timetable says about this leg: {dep, arr, flown, term} or None when it does not cover it."""
    zd, za = t_z(leg["dep_iso"]), t_z(leg["arr_iso"])
    weekday = DAYS[datetime.datetime.fromtimestamp(leg["dep"] + zd * 60, datetime.timezone.utc).weekday()]
    found = None
    for r in rows or []:
        if r.get("from") != leg["from"]["code"] or r.get("to") != leg["to"]["code"]:
            continue
        dep = _nearest(leg["dep"], zd, r.get("dep") or "")
        if dep is None:
            continue
        flown = not r.get("days") or weekday in r["days"]
        rank = (not flown, abs(dep - leg["dep"]))                # a row that flies on our weekday beats one that does not, then the closest time
        if found is None or rank < found["rank"]:
            arr = _nearest(leg["arr"] + (dep - leg["dep"]), za, r.get("arr") or "") or leg["arr"] + (dep - leg["dep"])
            found = {"dep": dep, "arr": arr, "flown": flown, "term": r.get("dep_term"), "rank": rank}
    return found


def from_board(leg, st, rows):
    """This leg's row in an airport's list of departures, or None."""
    want = st.get("sd") or leg["dep"]
    pick = None
    for r in rows or []:
        if r.get("no") != leg["no"] or r.get("from") != leg["from"]["code"] or not r.get("sched_dep"):
            continue
        if min(abs(r["sched_dep"] - want), abs(r["sched_dep"] - leg["dep"])) > 8 * H:
            continue
        if pick is None or abs(r["sched_dep"] - want) < abs(pick["sched_dep"] - want):
            pick = r
    return pick


def _digits(term):
    return "".join(ch for ch in str(term or "") if ch.isalnum()).upper().lstrip("T")


def judge_table(leg, st, seen):
    """Update st from the timetable. Returns the things worth telling, as (kind, value, extra) triples."""
    told = st.setdefault("told", {})
    events = []
    if abs(seen["dep"] - leg["dep"]) >= 300:
        st["sd"], st["sa"] = seen["dep"], seen["arr"]
        if told.get("retime") != seen["dep"]:
            told["retime"] = seen["dep"]
            events.append(("retime", seen["dep"], None))
    else:
        st.pop("sd", None)
        st.pop("sa", None)
        if told.pop("retime", None):
            events.append(("restored", leg["dep"], None))
    if not seen["flown"]:
        if not told.get("unlisted"):
            told["unlisted"] = 1
            events.append(("unlisted", 0, None))
    else:
        told.pop("unlisted", None)
    st["src"] = "table"
    return events


def judge_board(leg, st, seen, now):
    """Update st from the airport's list or the live flight. Returns the things worth telling."""
    told = st.setdefault("told", {})
    events = []
    sd = seen.get("sched_dep") or st.get("sd") or leg["dep"]
    if abs(sd - leg["dep"]) >= 300:
        st["sd"] = sd
        if seen.get("sched_arr"):
            st["sa"] = seen["sched_arr"]
        if told.get("retime") != sd:
            told["retime"] = sd
            events.append(("retime", sd, None))
    else:
        st.pop("sd", None)
        st.pop("sa", None)
        if told.pop("retime", None):
            events.append(("restored", leg["dep"], None))
    left = bool(seen.get("act_dep"))
    ed = seen.get("act_dep") or seen.get("est_dep") or (sd + seen["late"] * 60 if seen.get("late") else None)
    if ed and ed - sd >= 900:
        st["ed"] = ed
        if not left and (told.get("delay") is None or abs(ed - told["delay"]) >= 900):      # once it has left, a late departure is no longer news
            told["delay"] = ed
            events.append(("delay", ed, sd))
    else:
        st.pop("ed", None)
        if ed is not None and told.get("delay") is not None and ed - sd < 300 and not left:
            told.pop("delay")
            events.append(("ontime", sd, None))
    ea = seen.get("act_arr") or seen.get("est_arr")
    if ea:
        st["ea"] = ea
    status = seen.get("status") or "unknown"
    if status in ("cancelled", "diverted"):
        if told.get("status") != status:
            told["status"] = status
            events.append((status, 0, None))
    if seen.get("dep_term"):
        st["term"] = seen["dep_term"]
        ticket = _digits(leg["from"].get("term"))
        if ticket and _digits(seen["dep_term"]) != ticket and told.get("term") != seen["dep_term"]:
            told["term"] = seen["dep_term"]
            events.append(("term", seen["dep_term"], None))
    if seen.get("dep_gate"):
        st["gate"] = seen["dep_gate"]
        if told.get("gate") != seen["dep_gate"] and now >= sd - 3 * H and not seen.get("act_dep"):
            told["gate"] = seen["dep_gate"]
            events.append(("gate", seen["dep_gate"], None))
    if seen.get("belt"):
        st["belt"] = seen["belt"]
    landed = status == "landed" or bool(seen.get("act_arr"))
    if landed:
        if not told.get("landed"):
            told["landed"] = now
            told["belt"] = seen.get("belt") or ""
            events.append(("landed", seen.get("act_arr") or ea or now, seen.get("belt")))
        elif seen.get("belt") and not told.get("belt"):
            told["belt"] = seen["belt"]
            events.append(("belt", seen["belt"], None))
        if now - told["landed"] >= 25 * 60 or told.get("belt"):
            st["done"] = 1
        st["s"] = "landed"
    elif status in ("cancelled", "diverted"):
        st["s"] = status
    elif status == "active" or seen.get("act_dep"):
        st["s"] = "active"
    else:
        st["s"] = "scheduled"
    st["src"] = "board"
    return events


def _names(trip, keys):
    first = {p["k"]: p["first"] for p in trip.get("people") or []}
    names = [first.get(k, "") for k in keys if first.get(k)]
    if len(names) > 1:
        return ", ".join(names[:-1]) + " and " + names[-1]
    return names[0] if names else ""


def say(trip, leg, kind, value, extra=None):
    """Notices for one thing that happened to a flight: a list of {who, cat, title, body, urgent}."""
    no, zd, za = leg["no"], t_z(leg["dep_iso"]), t_z(leg["arr_iso"])
    airline = (trip.get("airlines") or {}).get(leg["al"], "the airline")
    on_board = list(leg["who"])
    others = [p["k"] for p in trip.get("people") or [] if p["k"] not in on_board]
    out = []

    def tell(who, cat, title, body, urgent=True):
        if who:
            out.append({"who": who, "cat": cat, "title": title, "body": body, "urgent": urgent})

    if kind == "retime":
        tell(on_board, "flight", no + " time changed",
             "Now " + when(trip, value * 1000, zd) + " from " + port_say(leg["from"]) + ". Your ticket says " + hm(leg["dep"] * 1000, zd) + ". Check with " + airline + ".")
    elif kind == "restored":
        tell(on_board, "flight", no + " back to the ticket time", "Leaves at " + hmz(trip, value * 1000, zd) + " again.")
    elif kind == "unlisted":
        tell(on_board, "flight", no + " is not in the timetable for that day", "The published timetable no longer lists it on that weekday. Check with " + airline + ".")
    elif kind == "delay":
        late = int(round((value - (extra or leg["dep"])) / 60.0))
        tell(on_board, "flight", no + " delayed", "Now expected to leave at " + hmz(trip, value * 1000, zd) + ", " + str(late) + " minutes late.")
    elif kind == "ontime":
        tell(on_board, "flight", no + " back on time", "Leaves at " + hmz(trip, value * 1000, zd) + ".")
    elif kind == "cancelled":
        tell(on_board, "flight", no + " shows as cancelled", "Check with " + airline + " now.")
    elif kind == "diverted":
        tell(on_board, "flight", no + " shows as diverted", "Check with " + airline + ".")
    elif kind == "term":
        tell(on_board, "flight", no + " terminal changed", "Now Terminal " + _digits(value) + " at " + (leg["from"].get("airport") or leg["from"]["city"]) + ". Your ticket says " + str(leg["from"].get("term")) + ".")
    elif kind == "gate":
        tell(on_board, "flight", no + " gate " + str(value), port_at(leg["from"]) + ".")
    elif kind == "landed":
        belt = " Bags on belt " + str(extra) + "." if extra else ""
        tell(on_board, "flight", no + " has landed", leg["to"]["city"] + ", " + hmz(trip, value * 1000, za) + "." + belt, urgent=False)
        tell(others, "group", _names(trip, on_board) + (" have" if len(on_board) > 1 else " has") + " landed", no + " reached " + leg["to"]["city"] + " at " + hmz(trip, value * 1000, za) + ".", urgent=False)
    elif kind == "belt":
        tell(on_board, "flight", "Bags on belt " + str(value), no + ", " + port_at(leg["to"]) + ".", urgent=False)
    return out


def status_of(leg, st, now):
    """What the app shows for this flight."""
    dep, arr = best(leg, st)
    told = st.get("told") or {}
    if not st.get("chk"):
        state = "none"
    elif st.get("s") in ("cancelled", "diverted", "landed"):
        state = st["s"]
    elif st.get("s") == "active":
        state = "air"
    elif told.get("unlisted"):
        state = "unlisted"
    elif st.get("ed"):
        state = "late"
    elif st.get("sd"):
        state = "changed"
    else:
        state = "ok"
    out = {"s": state, "dep": dep, "arr": arr, "tick": leg["dep"], "chk": st.get("chk", 0), "src": st.get("src", "")}
    for name in ("term", "gate", "belt"):
        if st.get(name):
            out[name] = st[name]
    return out
