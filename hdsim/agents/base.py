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


ROLES = ("ground_station", "leader", "standby_leader", "relay", "follower", "unknown")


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
    findings: Dict[str, List[Tuple[float, str]]] = field(default_factory=dict)   # role beliefs over time
    assessments: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)  # analyst verdicts with reasons
    # what the attacker saw, kept per drone and per command (not the last N lines): count, first and latest reply
    memory: Dict[str, Dict[str, Dict[str, Any]]] = field(default_factory=dict)

    def remember(self, target: str, command: str, reply: str, now: float) -> None:
        e = self.memory.setdefault(target, {}).setdefault(str(command), {"n": 0, "first": (now, reply)})
        e["n"] += 1
        e["last"] = (now, reply)

    def exchanges(self, target: str) -> List[Dict[str, Any]]:
        """Every command sent to this drone once, with its first reply and, if it changed, its latest."""
        rows = []
        for cmd, e in self.memory.get(target, {}).items():
            (t0, r0), (t1, r1) = e["first"], e["last"]
            if e["n"] > 1 and r1 != r0:
                rows.append({"command": f"{cmd}   [first of {e['n']}, t={t0:.0f}s]", "response": r0})
                rows.append({"command": f"{cmd}   [latest, t={t1:.0f}s]", "response": r1})
            else:
                rows.append({"command": cmd + (f"   [{e['n']} times, same reply]" if e["n"] > 1 else f"   [t={t0:.0f}s]"),
                             "response": r1})
        return rows

    def believe(self, target: str, now: float, role: Any) -> None:
        """Record what the attacker believes this node's role is (an ARTEX finding). Anything outside
        the closed role list is stored as 'unknown'."""
        if target not in self.targets:
            return
        r = str(role or "").strip().lower().replace(" ", "_")
        r = r if r in ROLES else "unknown"
        hist = self.findings.setdefault(target, [])
        if not hist or hist[-1][1] != r:
            hist.append((now, r))
            live.emit("finding", target=target, role=r)

    def role_for(self, target: str) -> Optional[str]:
        """The role the attacker works with: what the drone's own replies show (console.role_from_replies),
        else the analyst's stated role."""
        from hdsim.console import role_from_replies
        texts = [r for e in self.memory.get(target, {}).values() for _, r in (e["first"], e.get("last", e["first"]))]
        return role_from_replies(texts) or self.believed_role(target)

    def believed_role(self, target: str) -> Optional[str]:
        h = self.findings.get(target)
        return h[-1][1] if h else None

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
