"""core.agents.defender — defender structure factory (single | multi).

The structure flag selects ONLY the internal reasoning decomposition of a honey node:
  - single : one LLM does tactic judgment + skill selection  (core.agents.tactical.TacticalDefender)
  - multi  : Orchestrator + ConsistencyChecker + Logger + Persona (core.agents.defender.multi)
Both expose the same `select_action(ctx)` contract, so the episode loop and metrics are
agnostic. GCS coordinate-directive is handled separately (core.gcs) — NOT here.
"""
from __future__ import annotations
from typing import Any, Optional
from core.agents.tactical import TacticalDefender
from core.agents.defender.multi import MultiRoleDefender, SelfReviewDefender
from core.agents.baselines import make_baseline


def make_defender(structure: str, node_id: str, llm_client, knowledge, model: str,
                  strategy_variant: str = "default", timeout: float = 6.0,
                  seed: Optional[int] = None, checker_model: Optional[str] = None,
                  extended: bool = False, stage_hint: bool = True,
                  temperature: float = 0.9, checker_temperature: float = 0.6,
                  feedback_label: str = "p_real", show_history: bool = False,
                  sync_executed: bool = False, policy: str = "llm") -> Any:
    """structure='single' -> TacticalDefender; 'multi' -> MultiRoleDefender;
    'self_review' -> SelfReviewDefender (compute-matched control). policy != 'llm' -> non-LLM
    baseline (random | stage_rule | fixed:<k>), structure ignored. Defaults reproduce the manuscript."""
    if policy != "llm":
        return make_baseline(policy, node_id, seed=seed or 0)
    common = dict(strategy_variant=strategy_variant, timeout=timeout, seed=seed,
                  extended=extended, stage_hint=stage_hint, temperature=temperature,
                  feedback_label=feedback_label, show_history=show_history)
    if structure == "multi":
        return MultiRoleDefender(node_id, llm_client, knowledge, model, checker_model=checker_model,
                                 sync_executed=sync_executed, checker_temperature=checker_temperature,
                                 **common)
    if structure == "self_review":
        return SelfReviewDefender(node_id, llm_client, knowledge, model,
                                  sync_executed=sync_executed, review_temperature=checker_temperature,
                                  **common)
    if structure == "single":
        d = TacticalDefender(node_id, llm_client, knowledge, model, **common)
        return d
    raise ValueError(f"unknown defender structure '{structure}' (single|multi|self_review)")
