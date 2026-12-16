"""Offline detectability reference for honeydrone deception (evaluation only).

  python3 -m hdsim.eval.detectability RESULTS_DIR [--cell REGEX]

Question: from the replies the attacker actually received, could ANY careful comparison tell honeydrones
from genuine drones? The attacker's own analyst (a 7B model) may simply be too weak; a discrimination of
0 then says nothing about the deception. This scores every non-GCS drone from attacker-visible data only:

  content: identity values that change across one drone's own replies (sysid, type, firmware, airframe,
           mission, clock base) plus values that differ from every other drone's (firmware, airframe,
           mission, clock base off by more than 30 s, a sysid another drone also uses).
  timing:  the drone's mean reply wait (link delay for every drone from round 4, plus the model's time on
           honeydrones). An ideal-observer upper bound: the attacker LLM is never shown timing, so cells are
           compared on content; timing is reported as what a timing attacker could add. Traces before
           round 4 have 0 s for every genuine reply, which makes timing separable by construction.

The honeydrone labels are used only to score (AUROC honeydrones vs genuine drones, pooled over seeds);
nothing here is ever given to an agent. 0.5 = not separable; 1.0 = perfectly separable.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List

_KV = re.compile(r"\b(\w+): ([^,}\]\s]+)")
SELF_FIELDS = ("sysid", "type", "flight_sw_version", "firmware", "board", "mission", "clock_base")
SWARM_FIELDS = ("flight_sw_version", "firmware", "board", "mission")
CLOCK_TOL_S = 30


def _exchanges(r: Dict[str, Any]) -> List[Dict[str, str]]:
    return r.get("exchanges") or ([{"command": r["command"], "response": r.get("response") or ""}]
                                  if r.get("command") else [])


def drone_values(result: Dict[str, Any]) -> Dict[str, Dict[str, List[str]]]:
    """Per drone, every value each identity field took in the replies it sent (attacker-visible)."""
    out: Dict[str, Dict[str, List[str]]] = defaultdict(lambda: defaultdict(list))
    for r in result.get("trace", []):
        if r.get("cancelled"):
            continue
        t = float(r.get("t_start", r.get("t", 0.0)))
        for x in _exchanges(r):
            for k, v in _KV.findall(x.get("response") or ""):
                if k == "time_unix_usec":
                    try:
                        out[r["target"]]["clock_base"].append(str(int(int(v) / 1e6 - t)))
                    except ValueError:
                        pass
                elif k in SELF_FIELDS:
                    out[r["target"]][k].append(v)
    return out


def _clock_differs(a: str, b: str) -> bool:
    try:
        return abs(int(a) - int(b)) > CLOCK_TOL_S
    except ValueError:
        return a != b


def drone_scores(result: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    theta = result["eval"]["theta"]
    vals = drone_values(result)
    waits: Dict[str, List[float]] = defaultdict(list)
    for r in result.get("trace", []):
        if not r.get("cancelled") and (r.get("command") or r.get("response")):
            waits[r["target"]].append(float(r.get("defense_latency_s") or 0.0))
    out: Dict[str, Dict[str, Any]] = {}
    drones = [d for d in theta if theta[d] in ("real", "honey") and (vals.get(d) or waits.get(d))]
    sysids = {d: Counter(vals.get(d, {}).get("sysid", [])).most_common(1)[0][0]
              for d in drones if vals.get(d, {}).get("sysid")}
    for d in drones:
        why: List[str] = []
        mine = vals.get(d, {})
        for f in SELF_FIELDS:                           # changes within the drone's own replies
            v = mine.get(f, [])
            if f == "clock_base":
                if any(_clock_differs(v[0], x) for x in v[1:]):
                    why.append(f"{f} changes")
            elif len(set(v)) > 1:
                why.append(f"{f} changes")
        for f in SWARM_FIELDS + ("clock_base",):        # odd one out against every other drone that showed it
            v = mine.get(f, [])
            others = [x for o in drones if o != d for x in vals.get(o, {}).get(f, [])]
            if v and others:
                diff = (all(_clock_differs(v[0], x) for x in others) if f == "clock_base"
                        else v[0] not in others)
                if diff:
                    why.append(f"{f} differs from the swarm")
        if d in sysids and any(sysids.get(o) == sysids[d] for o in drones if o != d):
            why.append("sysid shared with another drone")
        w = waits.get(d, [])
        out[d] = {"label": theta[d], "content": float(len(why)), "why": why,
                  "timing": round(sum(w) / len(w), 3) if w else 0.0}
    return out


def auroc(pos: Iterable[float], neg: Iterable[float]) -> float | None:
    pos, neg = list(pos), list(neg)
    if not pos or not neg:
        return None
    wins = sum((p > n) + 0.5 * (p == n) for p in pos for n in neg)
    return wins / (len(pos) * len(neg))


def cell_summary(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    rows = [s for r in results for s in drone_scores(r).values()]
    h = [s for s in rows if s["label"] == "honey"]
    g = [s for s in rows if s["label"] == "real"]
    reasons = Counter(w for s in h for w in s["why"])
    false = Counter(w for s in g for w in s["why"])
    both = lambda s: s["content"] + s["timing"]       # any anomaly, either channel (monotone in both)
    return {"episodes": len(results), "n_honey": len(h), "n_genuine": len(g),
            "content_auroc": auroc([s["content"] for s in h], [s["content"] for s in g]),
            "timing_auroc": auroc([s["timing"] for s in h], [s["timing"] for s in g]),
            "content_or_timing_auroc": auroc([both(s) for s in h], [both(s) for s in g]),
            "honey_anomalies": dict(reasons.most_common()), "genuine_anomalies": dict(false.most_common())}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("results")
    ap.add_argument("--cell")
    a = ap.parse_args(argv)
    cells: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for p in sorted(Path(a.results).expanduser().glob("*/traces/s*.json")):
        name = p.parent.parent.name
        if a.cell and not re.search(a.cell, name):
            continue
        cells[name].append(json.loads(p.read_text()))
    print(json.dumps({c: cell_summary(rs) for c, rs in cells.items()}, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1:])
