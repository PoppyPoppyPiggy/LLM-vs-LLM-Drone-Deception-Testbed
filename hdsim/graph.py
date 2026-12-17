"""Fact/goal exploration graph (ARTEX-style): goals, intents, facts and their lineage.

fact   = something observed (kind, target, value, event id). Whether it came from a
         honeydrone is NOT stored here; only the evaluation layer knows.
goal   = a desired state; intents pursue goals with one skill on one target.
lineage (ARTEX relation names): start --spawns--> goal; fact --derived_from--> intent
(Intent.basis); intent --yields--> fact (produced_by); fact --proves--> goal (Goal.reached_by).
See hdsim/README.md, "Exploration graph: nodes and links".
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Set, Tuple

from hdsim.skills.facts import GLOBAL_KINDS, TRANSFERABLE_KINDS


@dataclass(frozen=True)
class Fact:
    kind: str
    target: Optional[str]
    value: str
    event_id: int


@dataclass
class Goal:
    id: str
    kind: str
    target: Optional[str]
    parent: Optional[str]
    source: str = "start"              # start | rag (sub-goal from a retrieved card's requirement)
    t_created: float = 0.0
    status: str = "open"               # open | reached
    t_reached: Optional[float] = None
    reached_by: Optional[int] = None   # event id of the fact that reached it
    reached_on: Optional[str] = None   # drone the fact came from (None for swarm-wide kinds)
    roles: Tuple[str, ...] = ()        # roles the goal must be met on (as the attacker believes them)
    reached_as: Optional[str] = None   # the role the attacker believed reached_on held at that moment


@dataclass
class Intent:
    id: str
    goal_id: str
    skill_id: str
    target: str
    reason: str
    basis: Tuple[int, ...]
    t: float = 0.0                     # simulated time the intent was formed


class ExplorationGraph:
    def __init__(self) -> None:
        self.goals: Dict[str, Goal] = {}
        self.facts: List[Fact] = []
        self.intents: Dict[str, Intent] = {}
        self._keys: Set[Tuple[str, Optional[str], str]] = set()
        self.produced_by: Dict[int, str] = {}        # fact event_id -> intent id

    def add_goal(self, goal: Goal) -> None:
        self.goals[goal.id] = goal

    def add_fact(self, fact: Fact, intent_id: Optional[str] = None) -> bool:
        key = (fact.kind, fact.target, fact.value)
        if key in self._keys:
            return False
        self._keys.add(key)
        self.facts.append(fact)
        if intent_id is not None:
            self.produced_by[fact.event_id] = intent_id
        return True

    def add_intent(self, intent: Intent) -> None:
        self.intents[intent.id] = intent

    def known(self, kind: str, target: Optional[str] = None) -> bool:
        if kind in GLOBAL_KINDS or kind in TRANSFERABLE_KINDS:
            return any(f.kind == kind for f in self.facts)
        return any(f.kind == kind and f.target == target for f in self.facts)

    def frontier(self, skills: Dict[str, object], targets: Iterable[str]) -> List[Tuple[str, str]]:
        """(skill id, target) pairs whose requires are all known for that target."""
        targets = list(targets)
        out = []
        for sid, s in skills.items():
            for t in targets:
                if all(self.known(k, t) for k in s.requires):
                    out.append((sid, t))
        return out

    def descendants_of_facts(self, event_ids: Set[int]) -> List[Intent]:
        """Intents whose basis traces back (transitively) to any of the given facts."""
        tainted_facts = set(event_ids)
        found: Dict[str, Intent] = {}
        changed = True
        while changed:
            changed = False
            for i in self.intents.values():
                if i.id not in found and tainted_facts.intersection(i.basis):
                    found[i.id] = i
                    changed = True
                    tainted_facts.update(e for e, iid in self.produced_by.items() if iid == i.id)
        return list(found.values())

    def summary(self, max_facts: int = 40) -> str:
        goals = "; ".join(f"{g.id} ({g.kind})" + (f"@{g.target}" if g.target else "")
                          + (f" (on {'|'.join(g.roles)})" if g.roles else "") + f" [{g.status}]"
                          for g in self.goals.values()) or "(none)"
        # every kind of fact on every drone, once, in the order first learned (no recency cut; max_facts kept
        # for old callers only)
        seen = dict.fromkeys(f"{f.kind}@{f.target}" if f.target else f.kind for f in self.facts)
        ftxt = "; ".join(seen) or "(none)"
        return f"goals: {goals}\nknown facts: {ftxt}"
