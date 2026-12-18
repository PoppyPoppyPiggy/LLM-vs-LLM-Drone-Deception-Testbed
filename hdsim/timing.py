"""LLM reasoning time on the simulated clock.

An LLM call is not free in simulated time: while the attacker planner reasons, nothing new is
planned; while a honeydrone's worker composes its answer, the attacker waits for the reply. Charging
measured wall time would make runs depend on the machine's load, so time is charged from the token
counts the model reports, at fixed throughput rates (calibrated once on the experiment machine and
recorded in the spec):

    think_s = overhead_s + prompt_tokens / prompt_tps + completion_tokens / gen_tps

mode "measured" charges the compute time Ollama reports for each call (prompt_eval_duration +
eval_duration), i.e. the real model's time without queueing behind other calls or model loading; a call
without those fields falls back to the token formula. mode "wall" charges each call's wall time as it
happened (model loading, server overhead and queueing behind other calls on the same GPU included). mode "off" charges nothing (the pre-revision
assumption, kept as an ablation).
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, Optional

def task_tag() -> Optional[int]:
    """The running asyncio task, as recorded on each LLM call (None outside a task)."""
    import asyncio
    try:
        t = asyncio.current_task()
    except RuntimeError:
        return None
    return None if t is None else id(t)


def own(calls: Iterable[Dict[str, Any]]) -> list:
    """The calls the current task made. In real-time cells handlers run concurrently, so a slice of the global
    call list also holds other handlers' calls; a call without a tag (discrete mode, older records) counts."""
    me = task_tag()
    return [c for c in calls if c.get("task") is None or me is None or c.get("task") == me]


DEFAULT = {"mode": "tokens", "prompt_tps": 2000.0, "gen_tps": 60.0, "overhead_s": 0.2}


def rates(cfg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    r = dict(DEFAULT)
    r.update(cfg or {})
    return r


def think_s(calls: Iterable[Dict[str, Any]], r: Dict[str, Any]) -> float:
    if r.get("mode", "tokens") == "off":
        return 0.0
    total = 0.0
    for c in calls:
        if r.get("mode") == "wall" and c.get("latency_ms") is not None:   # as it took, queueing included
            total += float(c["latency_ms"]) / 1000.0
            continue
        if r.get("mode") == "measured":           # the compute time Ollama reports (no queueing, no load)
            g = gpu_s(c)
            if g is not None:
                total += g
                continue
        p = float(c.get("prompt_tokens") or 0)
        g = float(c.get("completion_tokens") or 0)
        total += float(r["overhead_s"]) + p / float(r["prompt_tps"]) + g / float(r["gen_tps"])
    return round(total, 3)


def gpu_s(c: Dict[str, Any]) -> Optional[float]:
    """Model compute seconds Ollama reports for one call (prompt + generation), if it reported them."""
    a, b = c.get("prompt_ns"), c.get("eval_ns")
    if a is None and b is None:
        return None
    return ((a or 0) + (b or 0)) / 1e9
