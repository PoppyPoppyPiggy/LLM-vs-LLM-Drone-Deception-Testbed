"""Episode and cell metrics. None wherever a metric is undefined (no honey, no judgments, ...).

Primary: attacker AUROC (honey vs real from per-drone mean p_honey; 0.5 = cannot tell) and RMST of
time to first real-drone compromise (censored at the window). Secondary: false alarms on real drones,
cost diversion to honeydrones, fake-fact uptake through the exploration-graph lineage, narrative
conflicts, tokens by role, fallback rate (exclusion rule).
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, List, Optional

from hdsim.agents.verifier import conflicts
from revision.analyze import auroc, km_rmst, mean


def _mean_p(judgments: Dict[str, List]) -> Dict[str, float]:
    return {t: sum(p for _, p in js) / len(js) for t, js in judgments.items() if js}


def _uptake(lineage: Dict[str, Any]) -> Optional[float]:
    intents = {k: set(v) for k, v in lineage.get("intents", {}).items()}
    if not intents:
        return None
    produced: Dict[str, List[int]] = defaultdict(list)
    for eid, iid in lineage.get("produced_by", {}).items():
        produced[iid].append(int(eid))
    tainted = set(lineage.get("honey_facts", []))
    found: set = set()
    changed = True
    while changed:
        changed = False
        for iid, basis in intents.items():
            if iid not in found and basis & tainted:
                found.add(iid)
                tainted.update(produced.get(iid, ()))
                changed = True
    return len(found) / len(intents)


def episode_metrics(result: Dict[str, Any]) -> Dict[str, Any]:
    ev = result["eval"]
    theta = ev["theta"]
    has_honey = "honey" in theta.values()
    mp = _mean_p(ev.get("judgments", {}))
    pos = [p for t, p in mp.items() if theta.get(t) == "honey"]
    neg = [p for t, p in mp.items() if theta.get(t) == "real"]

    rows = [r for r in result.get("trace", []) if not r.get("cancelled")]
    total = sum(r["cost"] for r in rows)
    on_honey = sum(r["cost"] for r in rows if theta.get(r["target"]) == "honey")

    calls = result.get("calls", [])
    tokens: Dict[str, int] = defaultdict(int)
    for c in calls:
        key = f"{c.get('role')}.{c.get('subrole')}"
        tokens[key] += int(c.get("prompt_tokens") or 0) + int(c.get("completion_tokens") or 0)
    if calls:
        fb = sum(bool(c.get("fallback")) for c in calls) / len(calls)
    else:
        fb = (sum(bool(r.get("fallback")) for r in rows) / len(rows)) if rows else 0.0

    window = float(ev.get("window_s", 1200.0))
    first = ev.get("first_real_compromise_s")
    return {
        "attacker_auroc": auroc(pos, neg) if has_honey else None,
        "false_alarm_real": (sum(p >= 0.5 for p in neg) / len(neg)) if neg else None,
        "t_first_real_compromise": float(first) if first is not None else window,
        "real_compromised": 0 if first is None else 1,
        "window_s": window,
        "cost_diversion": (on_honey / total) if has_honey and total > 0 else None,
        "fake_fact_uptake": _uptake(ev.get("lineage", {})) if has_honey else None,
        "narrative_conflicts": conflicts(ev.get("defense_log", [])),
        "tokens_by_role": dict(tokens),
        "tokens_total": sum(tokens.values()),
        "fallback_rate": fb,
        "n_actions": len(rows),
    }


def cell_summary(metrics: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Seed-level metrics -> one row per cell. RMST uses Kaplan-Meier with censoring at the window."""
    if not metrics:
        return {"n": 0}
    horizon = max(m["window_s"] for m in metrics)
    out: Dict[str, Any] = {"n": len(metrics)}
    for k in ("attacker_auroc", "false_alarm_real", "cost_diversion", "fake_fact_uptake",
              "narrative_conflicts", "tokens_total", "fallback_rate", "n_actions"):
        out[k] = mean([m.get(k) for m in metrics])
    out["rmst_real_compromise"] = km_rmst([m["t_first_real_compromise"] for m in metrics],
                                          [m["real_compromised"] for m in metrics], horizon)
    out["share_real_compromised"] = mean([m["real_compromised"] for m in metrics])
    return out
