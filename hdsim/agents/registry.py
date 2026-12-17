"""Name -> policy factory. Experiment specs refer to policies only by these names."""
from __future__ import annotations

import importlib
from typing import Callable, Dict


def _lazy(module: str, cls: str, **fixed) -> Callable[..., object]:
    def factory(**kw):
        mod = importlib.import_module(f"hdsim.agents.{module}")
        return getattr(mod, cls)(**fixed, **kw)
    factory.__name__ = f"{module}.{cls}"
    return factory


REGISTRY: Dict[str, Callable[..., object]] = {
    "atk.scripted": _lazy("attacker", "ScriptedAttacker"),
    "atk.single": _lazy("attacker", "SingleLLMAttacker"),
    "atk.planner_worker": _lazy("attacker", "PlannerWorkerAttacker"),
    "def.none": _lazy("defender", "NoHoney"),
    "def.dummy": _lazy("defender", "Dummy"),
    "def.random": _lazy("defender", "RandomDef"),
    "def.rule": _lazy("defender", "RuleDef"),
    "def.rule_shared": _lazy("defender", "RuleShared"),
    "def.lure_only": _lazy("defender", "LureOnly"),
    "def.deceive_only": _lazy("defender", "DeceiveOnly"),
    "def.llm_planned": _lazy("defender", "LLMPlanned"),
    "def.oracle": _lazy("defender", "Oracle"),
    "def.concealed": _lazy("defender", "Concealed"),
    "def.llm_single": _lazy("defender", "LLMSingle"),
    "def.llm_self_review": _lazy("defender", "LLMSelfReview"),
    "def.swarm_pw": _lazy("defender", "SwarmPlannerWorker"),
    "def.team": _lazy("defender", "DefenseTeam"),
}
REGISTRY.update({f"def.fixed:S{i}": _lazy("defender", "Fixed", skill_id=f"S{i}") for i in range(1, 15)})


def make(name: str, **kw) -> object:
    if name not in REGISTRY:
        raise KeyError(f"unknown policy {name!r}; known: {sorted(REGISTRY)}")
    return REGISTRY[name](**kw)
