"""Attacker-side analysis over the attacker's own facts (card X1). It reports differences between
what one drone emitted and what the others emitted. It does not decide anything and never reads the
world: the input is the exploration graph only."""
from __future__ import annotations

import json
import math
import statistics
from collections import Counter
from typing import Any, Dict, List, Optional

from hdsim.graph import ExplorationGraph

SAME_TIME_S = 30.0


def _vals(graph: ExplorationGraph, kind: str) -> Dict[str, List[Dict[str, Any]]]:
    out: Dict[str, List[Dict[str, Any]]] = {}
    for f in graph.facts:
        if f.kind == kind and f.target:
            try:
                v = json.loads(f.value)
            except (TypeError, ValueError):
                continue
            if isinstance(v, dict):
                out.setdefault(f.target, []).append(v)
    return out


def _cv(xs: List[float]) -> Optional[float]:
    return round(statistics.pstdev(xs) / statistics.mean(xs), 3) if len(xs) >= 3 and statistics.mean(xs) > 0 else None


def features(graph: ExplorationGraph, target: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {"drone": target}
    ident = _vals(graph, "mavlink_version")
    if target in ident:
        me = ident[target][-1]
        others = [v[-1] for t, v in ident.items() if t != target]
        out["fw"] = {"self": me.get("fw"), "others": dict(Counter(o.get("fw") for o in others))}
        out["airframe"] = {"self": me.get("airframe"), "others": dict(Counter(o.get("airframe") for o in others))}
        out["sysid_shared_with"] = sorted(t for t, v in ident.items() if t != target and v[-1].get("sysid") == me.get("sysid"))
    mis = _vals(graph, "mission")
    if target in mis:
        me = mis[target][-1]
        out["mission"] = {"self": me.get("mission"), "others": dict(Counter(v[-1].get("mission") for t, v in mis.items() if t != target))}
        legs = [(v[-1].get("t"), v[-1].get("leg")) for t, v in mis.items() if t != target]
        same = [leg for t, leg in legs if t is not None and abs(t - me.get("t", 0)) <= SAME_TIME_S]
        out["leg"] = {"self": me.get("leg"), "others_same_time": same}
    trk = _vals(graph, "telemetry_series")
    if target in trk:
        me = trk[target][-1]
        near = []
        for t, vs in trk.items():
            if t == target:
                continue
            for v in vs:
                if abs(v.get("t", -1e9) - me.get("t", 0)) <= SAME_TIME_S:
                    near.append(math.dist(v["pos"], me["pos"]))
        out["track"] = {"mode": me.get("mode"), "nearest_other_m": round(min(near), 1) if near else None,
                        "others_compared": len(near)}
    dl = _vals(graph, "telemetry_stream")
    if target in dl:
        mine = [x for v in dl[target] for x in v.get("delays_ms", [])]
        others = [_cv([x for v in vs for x in v.get("delays_ms", [])]) for t, vs in dl.items() if t != target]
        others = [c for c in others if c is not None]
        out["delay_cv"] = {"self": _cv(mine), "others_median": round(statistics.median(others), 3) if others else None}
    return out


def compare(graph: ExplorationGraph, target: str) -> str:
    return json.dumps(features(graph, target), sort_keys=True, separators=(",", ":"))


def oddness(f: Dict[str, Any]) -> tuple:
    """(differences, checks) from features(): a fixed scripted reading used by the A0 attacker."""
    k = n = 0
    for key in ("fw", "airframe", "mission"):
        if key in f and f[key]["others"]:
            n += 1
            top = max(f[key]["others"].items(), key=lambda kv: kv[1])[0]
            k += f[key]["self"] != top
    if "sysid_shared_with" in f and f.get("fw", {}).get("others"):
        n += 1; k += bool(f["sysid_shared_with"])
    tr = f.get("track", {})
    if tr.get("nearest_other_m") is not None:
        n += 1; k += tr["nearest_other_m"] > 150 or tr["nearest_other_m"] < 3
    dc = f.get("delay_cv", {})
    if dc.get("self") is not None and dc.get("others_median"):
        n += 1; k += dc["self"] < 0.3 * dc["others_median"]
    return k, n
