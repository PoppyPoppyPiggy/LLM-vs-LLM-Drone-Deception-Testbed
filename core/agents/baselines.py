"""core.agents.baselines — non-LLM defender baselines (TIIS revision, Reviewer 2 comment 9).

All baselines expose the same `select_action(ctx)` contract as TacticalDefender, so the episode
loop is unchanged. None of them reads node type, attacker belief, or estimator output; they see
only the context the LLM defender sees (stage, attacker action, cue feedback, last skill).

  random       : uniform over the 5 skills, seeded per honeydrone.
  fixed:<k>    : always skill k (k = 0..4). Running all five and keeping the best one post hoc
                 gives the "best fixed tactic" oracle the reviewer asked for.
  stage_rule   : the stage -> skill rule from STAGE_OPTIMAL_5 (the same mapping the relevant
                 retrieval corpus describes), rotating within the stage's set so it does not
                 repeat the previous skill when an alternative exists.
"""
from __future__ import annotations
import random
from typing import Any, Dict, Optional
from core.deception.skills import DEFENDER_SKILLS_5, STAGE_OPTIMAL_5


class _Base:
    policy = "baseline"

    def __init__(self, node_id: str):
        self.node_id = node_id
        self.calls = 0
        self.fallbacks = 0
        self._last: Optional[int] = None

    def _out(self, idx: int, reason: str) -> Dict[str, Any]:
        self._last = idx
        return {"skill_idx": idx, "name": DEFENDER_SKILLS_5[idx], "reason": reason,
                "_fallback": False, "_latency_ms": 0.0}

    @property
    def fallback_rate(self) -> float:
        return 0.0

    async def close(self):
        return None


class RandomDefender(_Base):
    policy = "random"

    def __init__(self, node_id: str, seed: int = 0):
        super().__init__(node_id)
        self._rng = random.Random(f"{seed}:{node_id}")

    async def select_action(self, context: Dict[str, Any]) -> Dict[str, Any]:
        self.calls += 1
        return self._out(self._rng.randrange(len(DEFENDER_SKILLS_5)), "random baseline")


class FixedDefender(_Base):
    policy = "fixed"

    def __init__(self, node_id: str, skill_idx: int):
        super().__init__(node_id)
        if not 0 <= skill_idx < len(DEFENDER_SKILLS_5):
            raise ValueError(f"fixed skill index out of range: {skill_idx}")
        self.k = skill_idx

    async def select_action(self, context: Dict[str, Any]) -> Dict[str, Any]:
        self.calls += 1
        return self._out(self.k, f"fixed baseline ({DEFENDER_SKILLS_5[self.k]})")


class StageRuleDefender(_Base):
    policy = "stage_rule"

    async def select_action(self, context: Dict[str, Any]) -> Dict[str, Any]:
        self.calls += 1
        pv = int(context.get("phase_val", 0))
        cands = sorted(STAGE_OPTIMAL_5.get(pv, STAGE_OPTIMAL_5[0]))
        if self._last in cands and len(cands) > 1:            # rotate: avoid immediate repetition
            i = cands.index(self._last)
            idx = cands[(i + 1) % len(cands)]
        else:
            idx = cands[0]
        return self._out(idx, f"stage rule (stage {pv})")


def make_baseline(policy: str, node_id: str, seed: int = 0):
    if policy == "random":
        return RandomDefender(node_id, seed=seed)
    if policy == "stage_rule":
        return StageRuleDefender(node_id)
    if policy.startswith("fixed:"):
        return FixedDefender(node_id, int(policy.split(":", 1)[1]))
    raise ValueError(f"unknown baseline defender policy '{policy}' (random|stage_rule|fixed:<0-4>)")
