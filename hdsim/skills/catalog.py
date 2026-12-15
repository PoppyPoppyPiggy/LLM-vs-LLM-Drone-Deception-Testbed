"""Load and validate the attack / deception skill cards (YAML)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional, Tuple

import yaml

from hdsim.skills.facts import FACT_KINDS

HERE = Path(__file__).resolve().parent
INVARIANTS = ("physics", "timing", "cross_channel", "cross_node", "consequence")


@dataclass(frozen=True)
class AttackSkill:
    id: str
    name: str
    tactic: str
    intent: str
    requires: Tuple[str, ...]
    yields: Tuple[str, ...]
    noise: str
    duration_s: Tuple[float, float]
    cost: float
    flow: Tuple[str, ...]
    local: bool = False      # attacker-side analysis over its own facts; never touches the world


@dataclass(frozen=True)
class DeceptionSkill:
    id: str
    name: str
    engage: str
    counters: Tuple[str, ...]
    invariants: Tuple[str, ...]
    legacy: Optional[str]


def _load(path: Path):
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def load_attack_skills(path: Optional[Path] = None) -> Dict[str, AttackSkill]:
    out: Dict[str, AttackSkill] = {}
    for r in _load(Path(path) if path else HERE / "attack.yaml"):
        s = AttackSkill(id=r["id"], name=r["name"], tactic=r["tactic"], intent=r["intent"],
                        requires=tuple(r["requires"]), yields=tuple(r["yields"]), noise=r["noise"],
                        duration_s=(float(r["duration_s"][0]), float(r["duration_s"][1])),
                        cost=float(r["cost"]), flow=tuple(r["flow"]),
                        local=bool(r.get("local", False)))
        bad = [f for f in s.requires + s.yields if f not in FACT_KINDS]
        if bad:
            raise ValueError(f"{s.id}: unknown fact kinds {bad}")
        out[s.id] = s
    return out


def load_deception_skills(path: Optional[Path] = None) -> Dict[str, DeceptionSkill]:
    out: Dict[str, DeceptionSkill] = {}
    for r in _load(Path(path) if path else HERE / "deception.yaml"):
        d = DeceptionSkill(id=r["id"], name=r["name"], engage=r["engage"],
                           counters=tuple(r["counters"]), invariants=tuple(r["invariants"]),
                           legacy=r.get("legacy"))
        if any(i not in INVARIANTS for i in d.invariants):
            raise ValueError(f"{d.id}: unknown invariant")
        out[d.id] = d
    return out
