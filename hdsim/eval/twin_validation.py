"""Validation of the swarm twin for the paper (spec section 6), offline on recorded results only.

V1 network   INET twin vs the real Linux 802.11 stack (mac80211_hwsim + wmediumd). Rule revised 12/18 before any
             comparison (spec section 6): packet error rate within 0.05 at every distance (v1_per) and, under
             background load, one-way delay KS < 0.1 and medians within 10 % at every distance (v1_network).
             The idle run is descriptive only (both stacks give near-constant delays there).
V1b SiK      the twin's SiK link vs the firmware's TDM timing as a reference: latency per frame size by the same
             KS/median rule, saturated throughput within 10 % (v1b_sik).
V2 content   genuine-drone reply fields: emulator ("designer model") cells vs twin ("firmware") cells.
V3 timing    firmware response times per message type, as the ground station measured them.
V4 audit     contradictions on genuine drones (and their matched control) must be 0 in twin cells.
V5 health    twin validity and real-time firing lag per episode (lag p99 above 1 s: flagged for review).

    python3 -m hdsim.eval.twin_validation --twin RESULTS/<twin cell> --emulator RESULTS/<emulator cell> \\
        [--v1-inet inet.json --v1-hwsim hwsim.json] --out twin_validation.json
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List

KS_MAX, MEDIAN_REL_MAX, LAG_REVIEW_S = 0.1, 0.10, 1.0
PER_ABS_MAX, THROUGHPUT_REL_MAX = 0.05, 0.10


def ks_distance(a: List[float], b: List[float]) -> float:
    a, b = sorted(a), sorted(b)
    i = j = 0
    d = 0.0
    while i < len(a) and j < len(b):
        x = min(a[i], b[j])
        while i < len(a) and a[i] <= x:
            i += 1
        while j < len(b) and b[j] <= x:
            j += 1
        d = max(d, abs(i / len(a) - j / len(b)))
    return d


def v1_network(inet: Dict[Any, List[float]], hwsim: Dict[Any, List[float]]) -> Dict[str, Any]:
    rows, ok = {}, True
    for dist in sorted(set(inet) | set(hwsim)):
        a, b = inet.get(dist) or [], hwsim.get(dist) or []
        if not a or not b:
            rows[dist] = {"missing": "inet" if not a else "hwsim"}
            ok = False
            continue
        ks = ks_distance(a, b)
        ma, mb = statistics.median(a), statistics.median(b)
        rel = abs(ma - mb) / mb if mb else float("inf")
        row_ok = ks < KS_MAX and rel <= MEDIAN_REL_MAX
        ok &= row_ok
        rows[dist] = {"n_inet": len(a), "n_hwsim": len(b), "ks": round(ks, 4), "median_inet_s": ma,
                      "median_hwsim_s": mb, "median_rel": round(rel, 4), "pass": row_ok}
    return {"pass": bool(rows) and ok, "rule": f"KS < {KS_MAX} and |median diff| <= {MEDIAN_REL_MAX:.0%}",
            "by_distance": rows}


def v1_per(inet: Dict[Any, Any], hwsim: Dict[Any, Any]) -> Dict[str, Any]:
    """Packet error rate per distance; each side maps distance -> (lost, sent)."""
    rows, ok = {}, True
    for dist in sorted(set(inet) | set(hwsim)):
        a, b = inet.get(dist), hwsim.get(dist)
        if not a or not b or not a[1] or not b[1]:
            rows[dist] = {"missing": "inet" if not a or not a[1] else "hwsim"}
            ok = False
            continue
        pa, pb = a[0] / a[1], b[0] / b[1]
        row_ok = abs(pa - pb) <= PER_ABS_MAX
        ok &= row_ok
        rows[dist] = {"per_inet": pa, "per_hwsim": pb, "sent_inet": a[1], "sent_hwsim": b[1],
                      "diff": round(abs(pa - pb), 4), "pass": row_ok}
    return {"pass": bool(rows) and ok, "rule": f"|PER diff| <= {PER_ABS_MAX}", "by_distance": rows}


def v1b_sik(twin: Dict[Any, List[float]], reference: Dict[Any, List[float]], throughput_bps: float,
            reference_bps: float) -> Dict[str, Any]:
    """SiK link: latency per frame size (twin vs reference samples, KS/median rule) and saturated throughput."""
    lat = v1_network(twin, reference)
    rel = abs(throughput_bps - reference_bps) / reference_bps if reference_bps else float("inf")
    tp = {"twin_bps": throughput_bps, "reference_bps": reference_bps, "rel": round(rel, 4),
          "pass": rel <= THROUGHPUT_REL_MAX}
    return {"pass": lat["pass"] and tp["pass"], "latency_by_frame_size": lat["by_distance"], "throughput": tp,
            "rule": f"latency {lat['rule']}; throughput within {THROUGHPUT_REL_MAX:.0%}"}


_MSG = re.compile(r"^([A-Z_]+)\s*\{(.*)\}\s*$")


def _fields(text: str):
    for line in (text or "").splitlines():
        m = _MSG.match(line.strip())
        if not m:
            continue
        for part in m.group(2).split(", "):
            if ": " in part:
                k, v = part.split(": ", 1)
                yield f"{m.group(1)}.{k.strip()}", v.strip()


def _genuine_replies(results: List[Dict[str, Any]]):
    from hdsim.eval.detectability import _replies
    for res in results:
        theta = res["eval"]["theta"]
        for d, t, cmd, text in _replies(res):
            if theta.get(d) == "real":
                yield cmd, text
        for x in res["eval"].get("genuine_control") or []:
            yield x["command"], x.get("response") or ""


def v2_content(emulator: List[Dict[str, Any]], twin: List[Dict[str, Any]], top: int = 5) -> Dict[str, Any]:
    vals: Dict[str, Dict[str, Counter]] = defaultdict(lambda: {"emulator": Counter(), "firmware": Counter()})
    for side, rs in (("emulator", emulator), ("firmware", twin)):
        for _, text in _genuine_replies(rs):
            for k, v in _fields(text):
                vals[k][side][v] += 1
    out = {}
    for k, sides in sorted(vals.items()):
        e, f = sides["emulator"], sides["firmware"]
        out[k] = {"emulator": dict(e.most_common(top)), "firmware": dict(f.most_common(top)),
                  "distinct_emulator": len(e), "distinct_firmware": len(f), "differs": set(e) != set(f)}
    return out


def v3_timing(twin: List[Dict[str, Any]]) -> Dict[str, Any]:
    pooled: Dict[str, List[float]] = defaultdict(list)
    for res in twin:
        for k, vs in ((res["eval"].get("twin") or {}).get("response_times") or {}).items():
            pooled[k] += [float(v) for v in vs]
    out = {}
    for k, vs in sorted(pooled.items()):
        vs = sorted(vs)
        out[k] = {"n": len(vs), "median_s": statistics.median(vs), "p90_s": vs[min(len(vs) - 1, int(0.9 * len(vs)))],
                  "max_s": vs[-1]}
    return out


def v4_consistency(twin: List[Dict[str, Any]]) -> Dict[str, Any]:
    from hdsim.eval.detectability import consistency
    c = consistency(twin)
    g = c["genuine"]["contradictions"] + c["genuine_control"]["contradictions"]
    return {"pass": g == 0, "genuine_contradictions": g, "audit": c}


def v5_health(twin: List[Dict[str, Any]]) -> Dict[str, Any]:
    valid = invalid = review = again = 0
    reasons: Counter = Counter()
    for res in twin:
        tw = res["eval"].get("twin") or {}
        again += max(0, int(tw.get("bring_up_attempts", 1)) - 1)      # seeds run again after a failed bring-up
        if not tw.get("valid", False):
            invalid += 1
            reasons[tw.get("reason") or "unknown"] += 1
            continue
        lag = (res["eval"].get("clock") or {}).get("lag_p99_s")
        if lag is not None and lag > LAG_REVIEW_S:
            review += 1
        else:
            valid += 1
    return {"valid": valid, "review_lag": review, "invalid": invalid, "reasons": dict(reasons),
            "bring_up_reruns": again,
            "rule": f"valid twin and firing lag p99 <= {LAG_REVIEW_S} s"}


def _load(cell: str) -> List[Dict[str, Any]]:
    return [json.loads(p.read_text()) for p in sorted(Path(cell).expanduser().glob("traces/s*.json"))]


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description="Validate the swarm twin (V1-V5) from recorded results.")
    p.add_argument("--twin", required=True, help="results folder of a twin cell")
    p.add_argument("--emulator", help="results folder of the matched emulator cell (V2)")
    p.add_argument("--v1-inet", help="JSON {distance_m: [one-way delay s, ...]} measured in the INET twin")
    p.add_argument("--v1-hwsim", help="same, measured on mac80211_hwsim radios")
    p.add_argument("--out", default="twin_validation.json")
    a = p.parse_args(argv)
    twin = _load(a.twin)
    out: Dict[str, Any] = {"episodes": len(twin), "V3_timing": v3_timing(twin), "V4_consistency": v4_consistency(twin),
                           "V5_health": v5_health(twin)}
    if a.emulator:
        out["V2_content"] = v2_content(_load(a.emulator), twin)
    if a.v1_inet and a.v1_hwsim:
        rd = lambda f: {float(k): v for k, v in json.loads(Path(f).read_text()).items()}
        out["V1_network"] = v1_network(rd(a.v1_inet), rd(a.v1_hwsim))
    Path(a.out).write_text(json.dumps(out, indent=1))
    print(json.dumps({k: (v.get("pass") if isinstance(v, dict) and "pass" in v else "see file")
                      for k, v in out.items() if k != "episodes"}, indent=1))


if __name__ == "__main__":
    main()
