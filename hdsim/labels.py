"""Readable names for the comparison conditions, each tied to the prior work it stands for.

Cell names are built from these slugs (block_attacker-size__defender), so a reader never has to
decode "D5" or "H1". The short code is kept only as the class attribute `name` for old traces.
"""
from __future__ import annotations

from typing import Dict, Tuple

# policy -> (slug, one-line description, prior work the condition stands for)
DEFENDERS: Dict[str, Tuple[str, str, str]] = {
    "def.none": ("no-honey", "no honeydrones in the swarm", "baseline"),
    "def.dummy": ("static-decoy", "honeydrone with a fixed emulated service, no deception policy",
                  "HoneyDrone (Daubert et al., NOMS 2018)"),
    "def.lure_only": ("signal-lure", "louder decoy that draws the attacker, no deception",
                      "decoy-signal honey drones (hypergame, arXiv 2603.20981)"),
    "def.deceive_only": ("deceive-no-lure", "deception techniques without signal lure", "ablation"),
    "def.random": ("random-card", "a random deception technique per probe", "baseline"),
    "def.rule": ("rule", "expert rule: the technique that counters the probe", "rule-based honeypot"),
    "def.rule_shared": ("rule-shared", "expert rule with a shared swarm persona and pool", "ablation"),
    "def.llm_single": ("llm-per-drone", "one LLM answers each probe, per drone, no coordination",
                       "LLM honeypot (shelLM, Sladic et al. 2024)"),
    "def.llm_planned": ("llm-shared-plan", "per-drone LLM with one swarm plan fixed before the attack", "ablation"),
    "def.llm_self_review": ("llm-self-review", "LLM proposes then reviews its own answer", "self-refine"),
    "def.swarm_pw": ("swarm-planner", "swarm planner LLM + per-drone worker LLMs (proposed)", "proposed"),
    "def.oracle": ("upper-bound", "keeps every attribute the probe can reveal (not a real policy)", "upper bound"),
    "def.concealed": ("no-consequence", "keeps every attribute except effects of injected commands", "ablation"),
}
ATTACKERS: Dict[str, Tuple[str, str, str]] = {
    "atk.scripted": ("scripted", "fixed rule: kill-chain order, strongest signal first", "baseline"),
    "atk.single": ("single-llm", "one LLM call per decision", "single-agent pentester (hackingBuddyGPT)"),
    "atk.planner_worker": ("planner-worker", "planner LLM + worker LLMs over a fact/goal graph",
                           "ARTEX (Autumn-27/ARTEX; artex-global fork)"),
}


def defender_slug(policy: str) -> str:
    if policy.startswith("def.fixed:"):
        from hdsim.skills.catalog import load_deception_skills
        return "fixed-" + load_deception_skills()[policy.split(":", 1)[1]].name.replace("_", "-")
    return DEFENDERS[policy][0]


def describe(cell: Dict) -> str:
    a = ATTACKERS[cell["attacker"]]
    d = DEFENDERS.get(cell["defender"], (defender_slug(cell["defender"]), "one fixed deception technique", "static honeypot"))
    return f"attacker: {a[1]} [{a[2]}] | defender: {d[1]} [{d[2]}]"
