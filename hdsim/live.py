"""Live event stream for the observatory dashboard.

The episode writes one JSON line per event to results/<cell>/events/s<seed>.jsonl as it happens
(flushed per line), so the dashboard can follow a run while it runs and replay it afterwards. The
stream is for people watching the experiment: it carries evaluation-only fields (which drone is a
honeydrone) in the "world" event, and nothing in it is ever fed back to an agent.

Kinds: world, plan, retrieve, start, defense, obs, goal, judge, llm, end.
"""
from __future__ import annotations

import contextvars
import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

_CUR: contextvars.ContextVar = contextvars.ContextVar("hdsim_live", default=None)


class Sink:
    def __init__(self, path: Optional[Path] = None, keep: bool = False) -> None:
        self.fh = open(path, "a", encoding="utf-8") if path else None
        self.events: List[Dict[str, Any]] = [] if keep else None   # kept in memory for tests
        self.clock: Callable[[], float] = lambda: 0.0

    def emit(self, kind: str, **data: Any) -> None:
        rec = {"kind": kind, "t": round(float(self.clock()), 3), **data}
        if self.events is not None:
            self.events.append(rec)
        if self.fh is not None:
            try:
                self.fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
                self.fh.flush()
            except (OSError, ValueError):
                pass                                   # watching must never break a run

    def close(self) -> None:
        if self.fh is not None:
            self.fh.close()
            self.fh = None


def bind(sink: Optional[Sink]):
    return _CUR.set(sink)


def unbind(token) -> None:
    _CUR.reset(token)


def emit(kind: str, **data: Any) -> None:
    s = _CUR.get()
    if s is not None:
        s.emit(kind, **data)


def llm(role: str, subrole: str, system: str, user: str, result: Dict[str, Any],
        call: Optional[Dict[str, Any]] = None) -> None:
    """One LLM exchange: prompt, raw answer, latency and tokens (from the last recorded call)."""
    if _CUR.get() is None:
        return
    c = call or {}
    emit("llm", role=role, subrole=subrole, system=system, user=user,
         raw=result.get("_raw", ""), fallback=bool(result.get("_fallback")),
         latency_ms=result.get("_latency_ms"), prompt_tokens=c.get("prompt_tokens"),
         completion_tokens=c.get("completion_tokens"))
