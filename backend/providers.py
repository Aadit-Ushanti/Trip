"""Flight data from one provider, behind three plain calls. The rest of the job sees dicts with UTC seconds.

The key travels in the request address. So nothing in this file prints, logs or raises anything that could
contain an address: every failure becomes None."""
import json
import urllib.parse
import urllib.request

BASE = "https://airlabs.co/api/v9/"
STATUS = {"scheduled": "scheduled", "active": "active", "en-route": "active", "enroute": "active", "landed": "landed",
          "cancelled": "cancelled", "canceled": "cancelled", "diverted": "diverted", "redirected": "diverted", "incident": "diverted"}


def _fetch(url):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "kit"}), timeout=25) as answer:
            return json.loads(answer.read().decode("utf-8"))
    except Exception:
        return None


def _text(v):
    return str(v) if v not in (None, "") else None


def _first(v):
    return _text(v[0]) if isinstance(v, list) and v else None


def _when(row, name):
    v = row.get(name + "_ts")
    return int(v) if isinstance(v, (int, float)) and v > 0 else None


def _plain(row):
    late = row.get("dep_delayed")
    return {
        "no": row.get("flight_iata"), "from": row.get("dep_iata"), "to": row.get("arr_iata"),
        "sched_dep": _when(row, "dep_time"), "est_dep": _when(row, "dep_estimated"), "act_dep": _when(row, "dep_actual"),
        "sched_arr": _when(row, "arr_time"), "est_arr": _when(row, "arr_estimated"), "act_arr": _when(row, "arr_actual"),
        "status": STATUS.get(str(row.get("status") or "").lower(), "unknown"),
        "dep_term": _text(row.get("dep_terminal")), "dep_gate": _text(row.get("dep_gate")),
        "arr_term": _text(row.get("arr_terminal")), "arr_gate": _text(row.get("arr_gate")), "belt": _text(row.get("arr_baggage")),
        "late": int(late) if isinstance(late, (int, float)) else None,
    }


class Flights:
    """calls counts every request made, so the job can report and cap its use."""

    def __init__(self, key, fetch=None, cap=40):
        self.key, self.fetch, self.calls, self.cap = key, fetch or _fetch, 0, cap

    def _get(self, path, **params):
        if not self.key or self.calls >= self.cap:
            return None
        self.calls += 1
        params["api_key"] = self.key
        answer = self.fetch(BASE + path + "?" + urllib.parse.urlencode(params))
        if not isinstance(answer, dict) or "error" in answer:
            return None
        return answer.get("response")

    def timetable(self, no):
        """Published timetable rows for a flight number, local clock times: None when the service gave nothing usable."""
        rows = self._get("routes", flight_iata=no)
        if not isinstance(rows, list):
            return None
        return [{"from": r.get("dep_iata"), "to": r.get("arr_iata"), "dep": _text(r.get("dep_time")), "arr": _text(r.get("arr_time")),
                 "days": [str(d).lower() for d in (r.get("days") or [])], "dep_term": _first(r.get("dep_terminals")), "arr_term": _first(r.get("arr_terminals"))}
                for r in rows if isinstance(r, dict)]

    def board(self, airport, airline):
        """One airline's flights leaving one airport in the hours around now."""
        rows = self._get("schedules", dep_iata=airport, airline_iata=airline)
        if not isinstance(rows, list):
            return None
        return [_plain(r) for r in rows if isinstance(r, dict)]

    def live(self, no):
        """A flight that is in the air or about to leave. None when the service does not have it."""
        row = self._get("flight", flight_iata=no)
        return _plain(row) if isinstance(row, dict) and row.get("flight_iata") else None
