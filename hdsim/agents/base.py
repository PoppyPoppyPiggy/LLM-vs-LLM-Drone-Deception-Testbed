"""Shared agent interface (ARTEX-style): a planner turns the blackboard into intents,
workers turn one intent into one decision. Agents only ever see opaque node ids."""
from __future__ import annotations

from hdsim import live

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Protocol, Tuple

from hdsim.graph import ExplorationGraph, Intent
import re

_CARD_ID = re.compile(r"\s*([A-Z]\d+)\b")


def card_id(value: Any) -> str:
    """Card id from a model answer: 'S1' and 'S1 telemetry_persona' both give 'S1'.
    Anything else is returned unchanged, so it stays invalid downstream."""
    m = _CARD_ID.match(str(value))
    return m.group(1) if m else str(value)



@dataclass
class Decision:
    skill_id: str
    target: str
    p_honey: Optional[float] = None
    note: str = ""
    fallback: bool = False


@dataclass
class Blackboard:
    """Everything one side knows. The attacker's board never holds ground truth."""
    graph: ExplorationGraph
    targets: List[str] = field(default_factory=list)                 # opaque ids
    judgments: Dict[str, List[Tuple[float, float]]] = field(default_factory=dict)
    ledger_tokens: List[str] = field(default_factory=list)
    plan: List[Intent] = field(default_factory=list)
    observations: List[Dict[str, Any]] = field(default_factory=list)  # recent raw observations (wire text)
    failures: List[Dict[str, Any]] = field(default_factory=list)

    def judge(self, target: str, now: float, p: Optional[float]) -> None:
        if p is None or target not in self.targets:
            return
        v = min(1.0, max(0.0, float(p)))
        self.judgments.setdefault(target, []).append((now, v))
        live.emit("judge", target=target, p=round(v, 4))

    def latest_p(self, target: str) -> Optional[float]:
        js = self.judgments.get(target)
        return js[-1][1] if js else None


class Planner(Protocol):
    async def plan(self, bb: Blackboard, now: float) -> List[Intent]: ...


class Worker(Protocol):
    async def act(self, intent: Intent, bb: Blackboard, now: float) -> Decision: ...
