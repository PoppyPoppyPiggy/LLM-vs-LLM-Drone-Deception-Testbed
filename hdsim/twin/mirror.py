"""Mirror: what the swarm's own ground station received from each SITL drone, indexed by time.

Read-only with respect to the drones: it only stores messages the ground station received on its own link
and the time each standard request took to be answered. The genuine-drone responder (unit 5) and the twin's
mobility feed read from it.
"""
from __future__ import annotations

import bisect
import time
from collections import defaultdict
from typing import Any, Dict, List, Optional, Sequence, Tuple

POSITION = "GLOBAL_POSITION_INT"


class Mirror:
    GAP_S = 1.0
    def __init__(self) -> None:
        self.series: Dict[int, Dict[str, Tuple[List[float], List[Dict[str, Any]]]]] = defaultdict(dict)
        self.params: Dict[int, Dict[str, float]] = defaultdict(dict)
        self.param_count: Dict[int, int] = {}
        self.param_seen: Dict[int, List[Tuple[float, str]]] = defaultdict(list)
        self.last: Dict[int, float] = {}
        # silences over GAP_S between a drone's messages: t = start (episode clock), s = length, wall = unix time
        # the gap ended (to match it against the network twin's per-pair radio vectors)
        self.gaps: Dict[int, List[Dict[str, float]]] = defaultdict(list)
        self.pending: Dict[Tuple[int, str], List[float]] = defaultdict(list)
        self.resends: Dict[str, int] = {}
        self.rerequests: Dict[int, List[float]] = defaultdict(list)   # in-episode stream re-requests (GCS keep())
        self.rtt: Dict[str, List[float]] = defaultdict(list)

    def ingest(self, sysid: int, mtype: str, fields: Dict[str, Any], t: float) -> None:
        ts, vs = self.series[sysid].setdefault(mtype, ([], []))
        i = bisect.bisect_right(ts, t)
        ts.insert(i, t); vs.insert(i, dict(fields))
        prev = self.last.get(sysid)
        if prev is not None and t - prev > self.GAP_S:
            self.gaps[sysid].append({"t": round(prev, 3), "s": round(t - prev, 3), "wall": time.time()})
        self.last[sysid] = max(self.last.get(sysid, t), t)
        if mtype == "PARAM_VALUE":
            name = str(fields.get("param_id", "")).rstrip("\x00")
            self.params[sysid][name] = float(fields.get("param_value", 0.0))
            self.param_seen[sysid].append((t, name))
            if fields.get("param_count") is not None:
                self.param_count[sysid] = int(fields["param_count"])
        q = self.pending.get((sysid, mtype))
        if q:
            self.rtt[mtype].append(t - q.pop(0))

    def shift(self, dt: float) -> None:
        """Move every recorded time by dt (bring-up is recorded on its own clock, then rebased so the episode
        starts at 0 with everything received before it in the past)."""
        for d in self.series.values():
            for mtype, (ts, vs) in list(d.items()):
                d[mtype] = ([x + dt for x in ts], vs)
        for k in self.param_seen:
            self.param_seen[k] = [(x + dt, n) for x, n in self.param_seen[k]]
        self.last = {k: v + dt for k, v in self.last.items()}
        for g in self.gaps.values():
            for x in g:
                x["t"] = round(x["t"] + dt, 3)
        for k in self.pending:
            self.pending[k] = [x + dt for x in self.pending[k]]

    def stream_rerequest(self, sysid: int, t: float) -> None:
        """The ground station asked a heard drone for its streams again during the episode."""
        self.rerequests[sysid].append(round(t, 3))

    def request(self, sysid: int, answer_type: str, t: float, resend: bool = False) -> None:
        """The ground station sent a request whose answer is `answer_type`: time the firmware's answer. A resend of
        an unanswered request restarts its timer (the answer is to the send that reached a running firmware)."""
        q = self.pending[(sysid, answer_type)]
        if resend and q:
            q[-1] = t
            self.resends[answer_type] = self.resends.get(answer_type, 0) + 1
        else:
            q.append(t)

    def response_times(self, answer_type: str) -> List[float]:
        return list(self.rtt.get(answer_type, []))

    def _at(self, sysid: int, mtype: str, t: float) -> Optional[Dict[str, Any]]:
        s = self.series[sysid].get(mtype)
        if not s:
            return None
        i = bisect.bisect_right(s[0], t) - 1
        return dict(s[1][i]) if i >= 0 else None

    def state(self, sysid: int, t: float) -> Dict[str, Any]:
        """Everything known about one drone at time t (only messages received by then)."""
        if sysid not in self.series:
            raise KeyError(sysid)
        out: Dict[str, Any] = {}
        for mtype, key in (("HEARTBEAT", "heartbeat"), (POSITION, "position"), ("ATTITUDE", "attitude"),
                           ("GPS_RAW_INT", "gps"), ("SYS_STATUS", "sys_status"), ("SYSTEM_TIME", "system_time"),
                           ("AUTOPILOT_VERSION", "autopilot_version"), ("MISSION_COUNT", "mission_count"),
                           ("MISSION_CURRENT", "mission_current"), ("VFR_HUD", "vfr_hud")):
            v = self._at(sysid, mtype, t)
            if v is not None:
                out[key] = v
        known = {n for tt, n in self.param_seen[sysid] if tt <= t}
        out["params"] = {k: v for k, v in self.params[sysid].items() if k in known}
        out["param_count"] = self.param_count.get(sysid)
        out["params_complete"] = bool(out["param_count"]) and len(out["params"]) >= out["param_count"]
        seen = [tt for ts, _ in self.series[sysid].values() for tt in ts if tt <= t]
        out["age_s"] = round(t - max(seen), 6) if seen else None
        return out

    def fresh(self, sysids: Sequence[int], t: float, max_age_s: float) -> Tuple[bool, List[int]]:
        stale = [s for s in sysids if s not in self.last or t - self.last[s] > max_age_s]
        return not stale, stale

    def positions(self, t: float) -> Dict[int, Dict[str, Any]]:
        return {s: p for s in self.series if (p := self._at(s, POSITION, t)) is not None}

    def summary(self) -> Dict[str, Any]:
        return {"drones": sorted(self.series), "messages": {s: {m: len(v[0]) for m, v in d.items()}
                                                           for s, d in self.series.items()},
                "param_count": dict(self.param_count),
                "gaps": {s: [dict(x) for x in g] for s, g in self.gaps.items()},
                "resends": dict(self.resends),
                "stream_rerequests": {s: list(v) for s, v in self.rerequests.items()},
                "response_times": {m: len(v) for m, v in self.rtt.items()}}
