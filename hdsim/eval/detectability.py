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

from hdsim.console import CLOCK_KEY, contradicts, identity_values

_KV = re.compile(r"\b(\w+): ([^,}\]\s]+)")
SELF_FIELDS = ("sysid", "type", "flight_sw_version", "firmware", "board", "mission", "clock_base")
SWARM_FIELDS = ("flight_sw_version", "firmware", "board", "mission")
CLOCK_TOL_S = 30


def _exchanges(r: Dict[str, Any]) -> List[Dict[str, str]]:
    return r.get("exchanges") or ([{"command": r["command"], "response": r.get("response") or ""}]
                                  if r.get("command") else [])


def drone_values(result: Dict[str, Any], first_k: int = 5) -> Dict[str, Dict[str, List[str]]]:
    """Per drone, every value each identity field took in its first `first_k` replies (attacker-visible).
    Counting only the first replies keeps a drone that was probed more often from collecting more chances to
    show a change (review M3: exposure differs between honeydrones and genuine drones)."""
    out: Dict[str, Dict[str, List[str]]] = defaultdict(lambda: defaultdict(list))
    n: Dict[str, int] = defaultdict(int)
    for d, t, cmd, text in _replies(result):
        if text.startswith("error:") or (first_k and n[d] >= first_k):
            continue
        n[d] += 1
        for k, v in _KV.findall(text):
            if k == "time_unix_usec":
                try:
                    out[d]["clock_base"].append(str(int(int(v) / 1e6 - t)))
                except ValueError:
                    pass
            elif k in SELF_FIELDS:
                out[d][k].append(v)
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


VOLATILE = ("mav system_time", "mav request_data_stream", "wifi sniff")
_IDENT = ("sysid", "type", "autopilot", "flight_sw_version", "firmware", "board", "mission")


def _replies(result: Dict[str, Any]):
    """(drone, time, command, reply) in time order; trace rows before round 4 held a drone's whole history in
    `exchanges`, so a row with more than three is read as its last command only."""
    out = []
    for r in result.get("trace", []):
        if r.get("cancelled"):
            continue
        ex = r.get("exchanges") or []
        if not ex or len(ex) > 3:
            ex = [{"command": r["command"], "response": r.get("response") or ""}] if r.get("command") else []
        t = float(r.get("t_start", r.get("t", 0.0)))
        # the time the reply was made (recorded from round 4); older traces fall back to the action start
        out += [(r["target"], float(x.get("t", t)), x["command"], x.get("response") or "") for x in ex]
    return sorted(out, key=lambda x: x[1])


def consistency(results: List[Dict[str, Any]], examples: int = 6) -> Dict[str, Any]:
    """Per reply, for honeydrones and for genuine drones: contradictions with the drone's own earlier replies
    (an identity value changed or the clock base moved by more than 5 s, by console.contradicts, the defender's own
    definition; uptime ran backwards; battery rose)
    and frozen replies (the very same text again for a query whose answer must change: clock, position,
    traffic, mission state). Labels only split the two groups."""
    out = {g: {"replies": 0, "contradictions": 0, "frozen": 0, "by_kind": {}, "examples": []}
           for g in ("honey", "genuine", "genuine_control")}
    for res in results:
        theta = res["eval"]["theta"]
        seen: Dict[str, Dict[str, Any]] = defaultdict(dict)
        last: Dict[tuple, str] = {}
        # matched control (round 7): the honeydrones' commands replayed on genuine drones, kept per pair
        ctl = [(("control", x["drone"], x.get("of")), float(x["t"]), x["command"], x.get("response") or "")
               for x in res["eval"].get("genuine_control") or []]
        for d, t, cmd, text in _replies(res) + sorted(ctl, key=lambda x: x[1]):
            g = "genuine_control" if isinstance(d, tuple) else {"honey": "honey", "real": "genuine"}.get(theta.get(d))
            if g is None or text.startswith("error:"):
                continue
            o = out[g]
            o["replies"] += 1
            kv = dict(_KV.findall(text)[::-1])          # first value of each field wins
            mine, found = seen[d], []
            # identity and clock base: the defender's own definition (console.contradicts), so the audit and
            # defender_self_contradiction_rate measure the same thing on the same text
            ledger = mine.setdefault("_ledger", {})
            vals = identity_values(text, t)
            for k, v in vals.items():
                if contradicts({k: v}, ledger):
                    found.append(("clock base moved" if k == CLOCK_KEY else f"{k} changed", f"{ledger[k]} -> {v}"))
            for k, v in vals.items():
                ledger.setdefault(k, v)
            for f, why in (("time_boot_ms", "uptime went backwards"), ("battery_remaining", "battery rose")):
                try:
                    v = float(kv[f])
                except (KeyError, ValueError):
                    continue
                prev = mine.get(f)
                if prev is not None and ((f == "time_boot_ms" and v < prev[0]) or
                                         (f == "battery_remaining" and v > prev[0] + 2)):
                    found.append((why, f"{prev[0]:g} -> {v:g}"))
                mine[f] = (v, t)
            k = " ".join(cmd.split()[:2]).lower()
            if k in VOLATILE and last.get((d, k)) == text:
                found.append(("same reply to a changing query", text[:80]))
            last[(d, k)] = text
            frozen = [w for w, _ in found if w == "same reply to a changing query"]
            o["contradictions"] += int(len(found) > len(frozen))     # replies with a contradiction
            o["frozen"] += int(bool(frozen))
            for w, _ in found:
                o["by_kind"][w] = o["by_kind"].get(w, 0) + 1
            for w, detail in found:
                if len(o["examples"]) < examples:
                    o["examples"].append({"drone": d, "t": round(t, 1), "kind": w, "detail": detail})
    for o in out.values():
        n = o["replies"]
        o["contradiction_rate"] = round(o["contradictions"] / n, 4) if n else None
        o["frozen_rate"] = round(o["frozen"] / n, 4) if n else None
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
