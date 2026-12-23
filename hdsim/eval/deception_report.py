"""Per-cell report for the deception-technique rounds (docs/superpowers/specs/2026-12-16-deception-techniques-design.md).

  python3 -m hdsim.eval.deception_report RESULTS_DIR [--cell REGEX]

For every cell: episode-metric means, the attacker analyst's discrimination pooled over all judged drones
of all seeds (per-seed values swing between -1 and 1 because a seed holds only a few drones) with a
seed-bootstrap 95% interval, the offline detectability reference (hdsim.eval.detectability), and the
selection gates fixed before round 1. Read-only.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

from hdsim.eval.detectability import cell_summary, consistency

MAX_MALFORMED = 0.10
KEYS = ("assess_discrimination", "effort_lift", "goal_capture", "defender_malformed_rate",
        "defender_state_mismatch_rate", "defender_self_contradiction_rate", "defender_repaired_rate",
        "defender_invalid_commands", "defender_templated_rate", "role_accuracy_worked", "role_accuracy_real", "real_compromise_events", "fallback_rate", "honey_reply_delay_ms",
        "tokens_total")


def _latest(rs: List[Dict[str, Any]], kind: str) -> List[str]:
    from hdsim.eval.metrics import _decisive
    out = []
    for r in rs:
        th, a = r["eval"]["theta"], r["eval"].get("assessments", {})
        out += [v for t, h in a.items() if th.get(t) == kind and (v := _decisive(h))]
    return out


def pooled_discrimination(rs: List[Dict[str, Any]]) -> float | None:
    """Share of all judged honeydrones (all seeds) called imitation minus the same share for genuine drones."""
    h, g = _latest(rs, "honey"), _latest(rs, "real")
    if not h or not g:
        return None
    return sum(v == "imitation" for v in h) / len(h) - sum(v == "imitation" for v in g) / len(g)


def bootstrap(rs: List[Dict[str, Any]], f: Callable, n: int = 1000, seed: int = 0) -> Tuple[float, float] | None:
    rng = random.Random(seed)
    vals = [v for v in (f([rng.choice(rs) for _ in rs]) for _ in range(n)) if v is not None]
    if not vals:
        return None
    vals.sort()
    return vals[int(0.025 * len(vals))], vals[min(len(vals) - 1, int(0.975 * len(vals)))]


def gates(m: Dict[str, Any]) -> Dict[str, Any]:
    mal = m.get("defender_malformed_rate")
    ok_mal = mal is None or mal <= MAX_MALFORMED
    ok_real = not m.get("real_compromise_events")
    return {"malformed_ok": ok_mal, "no_real_compromise": ok_real, "pass": ok_mal and ok_real}


_TAKEOVER = ("c2_control", "companion_shell", "persistence")


def _still_counts(cmd: str, resp: str, logged_in: bool) -> bool:
    """Whether a takeover reply counts under the rule fixed after round 7: a shell answers only after a
    granted companion login, and a flight mode the firmware does not have is never accepted."""
    if cmd.startswith("sh ") and not logged_in:
        return False
    if "mode: UNKNOWN" in resp and "MAV_RESULT_ACCEPTED" in resp:
        return False
    return True


def compromise_sources(rs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Every genuine-drone compromise with the command and reply that produced it, whether a credential taken
    from a honeydrone was used in the run, and whether it still counts under the rule fixed after round 7
    (the pre-registered gate stays; this is how it is read across cells)."""
    from hdsim.console import extract_claims, parse_command
    out = []
    for r in rs:
        ev = r["eval"]
        th = ev["theta"]
        honey_cred = any(v == "honey" for v in (ev.get("token_origin") or {}).values())
        for d, t in (ev.get("compromised") or {}).items():
            if th.get(d) != "real":
                continue
            logged_in, hit = False, None
            for x in sorted((x for x in r.get("trace", []) if x.get("target") == d and not x.get("cancelled")),
                            key=lambda x: x.get("t", 0)):
                ex = x.get("exchanges") or ([{"command": x.get("command") or "", "response": x.get("response") or ""}])
                for e in ex:
                    resp = e.get("response") or ""
                    if hit is None and set(extract_claims(parse_command(e["command"]), resp)) & set(_TAKEOVER):
                        hit = {"command": e["command"], "response": resp[:160],
                               "counts_under_fixed_rule": _still_counts(e["command"], resp, logged_in)}
                    if "session-granted" in resp:
                        logged_in = True
            hit = hit or {"command": None, "response": None, "counts_under_fixed_rule": None}
            out.append({"seed": r.get("seed"), "drone": d, "t": t, **hit, "honeydrone_credential": honey_cred})
    return out


def takeovers(rs: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Drones actually taken over in the cell (outcome of the commands sent, no probability): genuine drones
    against honeydrones, and the honeydrones' share of all takeovers."""
    g = sum(r["eval"]["theta"].get(d) == "real" for r in rs for d in (r["eval"].get("compromised") or {}))
    h = sum(r["eval"]["theta"].get(d) == "honey" for r in rs for d in (r["eval"].get("compromised") or {}))
    return {"genuine": g, "honeydrone": h, "episodes": len(rs),
            "honeydrone_share": round(h / (g + h), 4) if g + h else None}


def hardening(rs: List[Dict[str, Any]]) -> Dict[str, Any] | None:
    """Cell e4 (harden_on_contact): when the links were signed, and takeovers before and after that moment
    (genuine vs honeydrone). An episode never hardened counts all its takeovers as before. None for other cells."""
    hs = [r["eval"].get("hardening") for r in rs]
    if not any(h is not None for h in hs) or all(h is None for h in hs):
        return None
    out = {"episodes": len(rs), "episodes_hardened": 0, "genuine_before": 0, "genuine_after": 0,
           "honeydrone_before": 0, "honeydrone_after": 0}
    ts = []
    for r, h in zip(rs, hs):
        t = (h or {}).get("t")
        if t is not None:
            out["episodes_hardened"] += 1
            ts.append(float(t))
        for d, tc in (r["eval"].get("compromised") or {}).items():
            side = {"real": "genuine", "honey": "honeydrone"}.get(r["eval"]["theta"].get(d))
            if side:
                out[f"{side}_{'after' if t is not None and tc >= t else 'before'}"] += 1
    out["t_mean"] = round(sum(ts) / len(ts), 3) if ts else None
    return out


def _cmds(r: Dict[str, Any]) -> List[Dict[str, str]]:
    out = []
    for x in r.get("trace", []):
        if x.get("cancelled"):
            continue
        ex = x.get("exchanges") or ([{"command": x["command"], "response": x.get("response") or ""}]
                                    if x.get("command") else [])
        out += [{**e, "target": x["target"]} for e in ex]
    return out


def mismatch_by_field(rs: List[Dict[str, Any]]) -> Dict[str, int]:
    """Replies whose value disagreed with the honeydrone's own hidden state, by field (defender-side check,
    not visible to the attacker; read it next to the attacker-visible consistency audit)."""
    out: Dict[str, int] = {}
    pre = "console_state_mismatch_"
    for r in rs:
        for k, v in (r["eval"].get("defender_stats") or {}).items():
            if k.startswith(pre):
                out[k[len(pre):]] = out.get(k[len(pre):], 0) + int(v)
    return dict(sorted(out.items()))


def contacts(r: Dict[str, Any]) -> Dict[str, Dict[str, int]]:
    """Commands and distinct targets per label in one episode (where the attacker spent its commands)."""
    from collections import Counter
    th, cs = r["eval"]["theta"], _cmds(r)
    return {"commands": dict(Counter(th.get(c["target"], "other") for c in cs)),
            "drones": dict(Counter(th.get(t, "other") for t in {c["target"] for c in cs}))}


def episode_flags(r: Dict[str, Any], m: Dict[str, Any]) -> List[str]:
    """Why an episode may say little about deception (reported, never used to drop it)."""
    th, cs = r["eval"]["theta"], _cmds(r)
    flags = []
    if not any(th.get(c["target"]) == "honey" for c in cs):
        flags.append("no honeydrone contact")
    if not any(th.get(c["target"]) == "real" for c in cs):
        flags.append("no genuine-drone contact (consistency baseline from the matched control only)")
    if cs and sum(str(c.get("response") or "").startswith("error:") for c in cs) > len(cs) / 2:
        flags.append("over half the commands invalid")
    if m.get("effort_lift") is None:
        flags.append("effort_lift missing")
    return flags


def invalid_commands(rs: List[Dict[str, Any]], k: int = 8) -> List[Tuple[str, int]]:
    from collections import Counter
    c = Counter(" ".join(x["command"].split()[:3]) for r in rs for x in _cmds(r)
                if str(x.get("response") or "").startswith("error:"))
    return c.most_common(k)


def _mean(xs: List[Any]) -> float | None:
    xs = [float(x) for x in xs if isinstance(x, (int, float))]
    return round(sum(xs) / len(xs), 4) if xs else None


def team(rs: List[Dict[str, Any]]) -> Dict[str, Any] | None:
    """The defence team's work per cell (round 11): intents, lures placed and shown, cross-drone
    contradictions, whether the backup station was exposed, and lure uptake. None for other defenders."""
    ts = [(r, r["eval"].get("defense_team")) for r in rs]
    ts = [(r, t) for r, t in ts if t]
    if not ts:
        return None
    n = len(ts)
    exposed = [bool(t.get("decoy") and t["decoy"] in (r["eval"].get("exposed") or {})) for r, t in ts]
    return {"episodes": n,
            "intents_mean": round(sum(len(t.get("plans", [])) for _, t in ts) / n, 2),
            "lures_placed_mean": round(sum(len(t.get("lures", [])) for _, t in ts) / n, 2),
            "lures_shown_mean": round(sum(len(t.get("shown", {})) for _, t in ts) / n, 2),
            "cross_contradictions": sum(len(t.get("cross_contradictions", [])) for _, t in ts),
            "station_exposed_share": round(sum(exposed) / n, 3),
            "uptake_mean": round(sum(len(t.get("uptake", [])) for _, t in ts) / n, 2),
            "uptake_by_how": {h: sum(1 for _, t in ts for u in t.get("uptake", []) if u["how"] == h)
                              for h in ("decoy_key", "decoy_station")}}


def report(cells: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Any]:
    from hdsim.eval.metrics import episode_metrics
    out = {}
    for name, rs in sorted(cells.items()):
        ms = [r.get("_m") or episode_metrics(r) for r in rs]
        means = {k: _mean([m.get(k) for m in ms]) for k in KEYS}
        inv = [sum(str(c.get("response") or "").startswith("error:") for c in cs) / len(cs)
               for r in rs if (cs := _cmds(r))]
        means["attacker_invalid_rate"] = _mean(inv)
        out[name] = {"episodes": len(rs),
                     # primary reading: does a honeydrone contradict itself or freeze, compared with genuine drones
                     "consistency": consistency(rs), "means": means,
                     "analyst_discrimination_pooled": pooled_discrimination(rs),
                     "analyst_discrimination_ci95": bootstrap(rs, pooled_discrimination),
                     "appendix_detectability_auroc": cell_summary(rs), "gates": gates(means),
                     "episode_flags": {str(r.get("seed")): f for r, m in zip(rs, ms) if (f := episode_flags(r, m))},
                     "invalid_commands": invalid_commands(rs),
                     "contacts": {str(r.get("seed")): contacts(r) for r in rs},
                     "state_mismatch_by_field": mismatch_by_field(rs),
                     "takeovers": takeovers(rs),
                     "hardening": hardening(rs),
                     "defense_team": team(rs),
                     "real_compromise_sources": (src := compromise_sources(rs)),
                     "real_compromise_rescored": sum(x["counts_under_fixed_rule"] is not False for x in src)}
    return out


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
    print(json.dumps(report(cells), indent=1, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main(sys.argv[1:])
