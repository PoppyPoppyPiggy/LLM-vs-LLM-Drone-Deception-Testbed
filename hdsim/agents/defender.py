"""Defender policies D0–D9. A defender is asked only about its own honeydrones (it deployed them);
it never learns anything about the real drones.

respond(node, attack_skill, now) -> (deception skill id | None, invariants maintained)

Maintaining invariants has a cost: a deception card keeps its own invariants, and a policy may keep
at most MAX_EXTRA more. Only the Oracle (D8, upper bound) and Concealed (D9, ablation) are exempt.
The swarm planner–worker (D7) additionally keeps cross_node while its shared story exists, and shares
one credential pool across honeydrones; that is the swarm mechanism under test.
"""
from __future__ import annotations

import random
from collections import Counter
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Set, Tuple

from core.llm_client import set_llm_context
from hdsim.agents import prompts
from hdsim.invariants import InvariantState, PROBES, AFTER_INJECTION
from hdsim.skills.catalog import INVARIANTS, AttackSkill, load_deception_skills
from hdsim.world import Node

MAX_EXTRA = 1
WORKER_SKILLS = tuple(f"S{i}" for i in range(1, 13))      # S13 is the swarm planner's role
Response = Tuple[Optional[str], Set[str]]


class DefenderBase:
    name = "D?"
    share_pool = False
    honey_ratio: Optional[float] = None       # D0 overrides the world's honey ratio

    def __init__(self, seed: int = 0, **_: Any) -> None:
        self.seed = seed
        self.ds = load_deception_skills()
        self.log: List[Dict[str, Any]] = []
        self.stats: Counter = Counter()
        self._pool: Dict[str, Set[str]] = {}

    # credential pool: shared across honeydrones only when the policy coordinates them
    def on_credential(self, node: Node, token: str) -> None:
        self._pool.setdefault("*" if self.share_pool else node.opaque, set()).add(token)

    def pool_for(self, node: Node) -> FrozenSet[str]:
        return frozenset(self._pool.get("*", set())) if self.share_pool else frozenset()

    def mission_of(self, node: Node) -> Optional[str]:
        return None

    def attach(self, honey: Iterable[Node]) -> None:
        """Called once per episode with the honeydrones this defender deployed."""

    def _card(self, sid: Optional[str]) -> Set[str]:
        return set(self.ds[sid].invariants) if sid in self.ds else set()

    def _done(self, node: Node, skill: AttackSkill, now: float, sid: Optional[str],
              keep: Set[str]) -> Response:
        self.log.append({"t": now, "node": node.opaque, "attack": skill.id, "skill": sid,
                         "maintained": sorted(keep), "mission": self.mission_of(node)})
        return sid, keep

    async def respond(self, node: Node, skill: AttackSkill, now: float,
                      inv: Optional[InvariantState] = None) -> Response:
        raise NotImplementedError


def _rule_choice(ds, attack_id: str) -> Optional[str]:
    for sid in WORKER_SKILLS:
        if attack_id in ds[sid].counters:
            return sid
    return None


class NoHoney(DefenderBase):
    """D0: the swarm has no honeydrones at all."""
    name = "D0"
    honey_ratio = 0.0

    async def respond(self, node, skill, now, inv=None) -> Response:
        return self._done(node, skill, now, None, set())


class Dummy(DefenderBase):
    """D1: honeydrones exist but run no deception (they look like hardened drones)."""
    name = "D1"

    async def respond(self, node, skill, now, inv=None) -> Response:
        return self._done(node, skill, now, None, set())


class Fixed(DefenderBase):
    """D2: one deception card for every probe."""
    name = "D2"

    def __init__(self, skill_id: str = "S5", seed: int = 0, **kw: Any) -> None:
        super().__init__(seed)
        if skill_id not in self.ds:
            raise KeyError(skill_id)
        self.skill_id = skill_id

    async def respond(self, node, skill, now, inv=None) -> Response:
        return self._done(node, skill, now, self.skill_id, self._card(self.skill_id))


class RandomDef(DefenderBase):
    """D3: a uniformly random worker card per probe."""
    name = "D3"

    def __init__(self, seed: int = 0, **kw: Any) -> None:
        super().__init__(seed)
        self.rng = random.Random(f"def-random:{seed}")

    async def respond(self, node, skill, now, inv=None) -> Response:
        sid = self.rng.choice(WORKER_SKILLS)
        return self._done(node, skill, now, sid, self._card(sid))


class RuleDef(DefenderBase):
    """D4: first card whose counters list the observed attack; otherwise keep the last card."""
    name = "D4"

    def __init__(self, seed: int = 0, **kw: Any) -> None:
        super().__init__(seed)
        self.last: Dict[str, str] = {}

    async def respond(self, node, skill, now, inv=None) -> Response:
        sid = _rule_choice(self.ds, skill.id) or self.last.get(node.opaque, "S1")
        self.last[node.opaque] = sid
        return self._done(node, skill, now, sid, self._card(sid))


class Oracle(DefenderBase):
    """D8 (upper bound): knows which invariants the probe checks and keeps all of them."""
    name = "D8"
    share_pool = True

    async def respond(self, node, skill, now, inv=None) -> Response:
        sid = _rule_choice(self.ds, skill.id) or "S1"
        probed = set(PROBES.get(skill.id, ())) | set(AFTER_INJECTION.get(skill.id, ()))
        if inv is not None:
            probed |= set(inv.probed(skill.id))
        return self._done(node, skill, now, sid, self._card(sid) | probed)


class Concealed(DefenderBase):
    """D9 (ablation): keeps every invariant except consequence."""
    name = "D9"
    share_pool = True

    async def respond(self, node, skill, now, inv=None) -> Response:
        sid = _rule_choice(self.ds, skill.id) or "S1"
        return self._done(node, skill, now, sid, set(INVARIANTS) - {"consequence"})


# ───────────────────────── LLM defenders ─────────────────────────
class _LLMDefender(DefenderBase):
    def __init__(self, llm: Any, model: str, temperature: float = 0.7, timeout: float = 120.0,
                 seed: int = 0, **kw: Any) -> None:
        super().__init__(seed)
        self.llm, self.model, self.temperature, self.timeout = llm, model, temperature, timeout
        self.history: Dict[str, List[str]] = {}
        self.cards = {k: self.ds[k] for k in WORKER_SKILLS}     # workers are offered S1–S12 only

    def mission_of(self, node: Node) -> Optional[str]:
        return f"m-{node.opaque}"          # each persona improvises its own mission

    def story_for(self, node: Node) -> Dict[str, Any]:
        return {"mission": self.mission_of(node), "roles": {node.opaque: node.role}}

    def _event(self, node: Node, skill: AttackSkill, now: float) -> Dict[str, Any]:
        hist = self.history.setdefault(node.opaque, [])
        ev = {"node": node.opaque, "skill": skill, "t": now, "history": list(hist)}
        hist.append(skill.id)
        return ev

    async def _call(self, subrole: str, system: str, user: str) -> Dict[str, Any]:
        set_llm_context(role="defender", subrole=subrole)
        self.stats["calls"] += 1
        return await self.llm.chat(self.model, system, user, format="json",
                                   temperature=self.temperature, timeout=self.timeout,
                                   options={"seed": self.seed})

    def _parse(self, r: Dict[str, Any]) -> Optional[Response]:
        if r.get("_fallback") or r.get("skill") not in WORKER_SKILLS:
            return None
        sid = r["skill"]
        card = self._card(sid)
        asked = r.get("maintain") if isinstance(r.get("maintain"), list) else []
        extra = [i for i in asked if i in INVARIANTS and i not in card][:MAX_EXTRA]
        return sid, card | set(extra)

    def _fallback(self, node, skill, now) -> Response:
        self.stats["fallback"] += 1
        return self._done(node, skill, now, None, set())


class LLMSingle(_LLMDefender):
    """D5: one LLM call per probe, per drone, no shared story."""
    name = "D5"

    async def respond(self, node, skill, now, inv=None) -> Response:
        ev = self._event(node, skill, now)
        res = self._parse(await self._call("worker", *prompts.defender_worker(ev, self.story_for(node), self.cards)))
        return self._done(node, skill, now, *res) if res else self._fallback(node, skill, now)


class LLMSelfReview(_LLMDefender):
    """D6: propose, then review own proposal (two calls per probe)."""
    name = "D6"

    async def respond(self, node, skill, now, inv=None) -> Response:
        ev = self._event(node, skill, now)
        story = self.story_for(node)
        r1 = await self._call("worker", *prompts.defender_worker(ev, story, self.cards))
        r2 = await self._call("review", *prompts.defender_review(ev, story, self.cards, r1))
        res = self._parse(r2) or self._parse(r1)
        return self._done(node, skill, now, *res) if res else self._fallback(node, skill, now)


class SwarmPlannerWorker(_LLMDefender):
    """D7: a swarm planner keeps one story (mission, roles, shared credential pool) and wakes on
    probes with a minimum gap; a worker per honeydrone answers each probe within that story."""
    name = "D7"
    share_pool = True

    def __init__(self, llm: Any, model: str, honey: Iterable[Node] = (), min_gap_s: float = 60.0,
                 **kw: Any) -> None:
        super().__init__(llm, model, **kw)
        self.min_gap_s = min_gap_s
        self.last_wake: Optional[float] = None
        self.story: Dict[str, Any] = {"mission": None, "roles": {n.opaque: n.role for n in honey}}
        self.recent: List[Dict[str, Any]] = []

    def mission_of(self, node: Node) -> Optional[str]:
        return self.story.get("mission")

    def story_for(self, node: Node) -> Dict[str, Any]:
        return {"mission": self.story.get("mission"), "roles": dict(self.story.get("roles", {})),
                "shared_credentials": len(self._pool.get("*", ()))}

    async def _maybe_plan(self, now: float) -> None:
        if self.last_wake is not None and now - self.last_wake < self.min_gap_s:
            return
        self.last_wake = now
        bb = {"story": self.story_for_planner(), "recent": self.recent[-12:],
              "assignments": {e["node"]: e["skill"] for e in self.log[-12:]}}
        r = await self._call("planner", *prompts.defender_planner(bb))
        if r.get("_fallback"):
            self.stats["planner_fallback"] += 1
            return
        if isinstance(r.get("mission"), str) and r["mission"].strip():
            self.story["mission"] = r["mission"].strip()[:40]
        if isinstance(r.get("roles"), dict):
            for k, v in r["roles"].items():
                if k in self.story["roles"] and isinstance(v, str):
                    self.story["roles"][k] = v[:20]

    def attach(self, honey: Iterable[Node]) -> None:
        self.story["roles"] = {n.opaque: n.role for n in honey}

    def story_for_planner(self) -> Dict[str, Any]:
        return {"mission": self.story.get("mission"), "roles": dict(self.story.get("roles", {}))}

    async def respond(self, node, skill, now, inv=None) -> Response:
        ev = self._event(node, skill, now)
        self.recent.append(ev)
        await self._maybe_plan(now)
        res = self._parse(await self._call("worker", *prompts.defender_worker(ev, self.story_for(node), self.cards)))
        if not res:
            return self._fallback(node, skill, now)
        sid, keep = res
        if self.story.get("mission"):
            keep = keep | {"cross_node"}
        return self._done(node, skill, now, sid, keep)
