"""Observation layer: execute one attack skill on one node and return what the attacker sees.

Ground truth (Node.theta, World.profile) is read here but never written into the
Observation text: the wire, fact values and tells are theta-free.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import FrozenSet, List, Optional, Tuple

from hdsim.graph import ExplorationGraph
from hdsim.invariants import (CREDENTIAL_MISMATCH, INJECTIONS, REAL_ANOMALY_RATE, TELL_OF,
                              InvariantState)
from hdsim.skills.catalog import AttackSkill, load_attack_skills, load_deception_skills
from hdsim.world import RECON_P, Node, World

_DEC = load_deception_skills()
CRED_KINDS = frozenset({"web_creds", "wifi_psk"})
FIRMWARE_FROM = frozenset({"E2", "E4", "I7"})
FIRMWARE_P = 0.3
DUMMY_P = 0.1           # honey node without deception (D1) answers like a hardened drone
UNCOUNTERED_P = 0.5     # honey node whose deception does not counter the skill
OWN_TOKEN_P = 0.8


@dataclass(frozen=True)
class Defense:
    skill_id: Optional[str]
    maintained: FrozenSet[str]
    pool: FrozenSet[str] = frozenset()


@dataclass
class Observation:
    success: bool
    facts: List[Tuple[str, str, str]] = field(default_factory=list)
    wire: str = "no response"
    tells: List[str] = field(default_factory=list)
    cancelled: bool = False


def _wire(skill: AttackSkill, ok: bool, facts, tells) -> str:
    kinds = sorted({k for k, _, _ in facts})
    return f"{skill.name} -> {'ok' if ok else 'failed'}; observed={kinds}; anomalies={sorted(tells)}"


def execute(skill: AttackSkill, target: Node, world: World, graph: ExplorationGraph,
            defense: Optional[Defense], rng: random.Random, token: Optional[str] = None,
            inv: Optional[InvariantState] = None) -> Observation:
    # a supplied credential token stands in for the credential facts on this target
    needed = [k for k in skill.requires if not (token is not None and k in CRED_KINDS)]
    if not all(graph.known(k, target.opaque) for k in needed):
        return Observation(False)
    inv = inv or InvariantState()
    deceiving = target.theta == "honey" and defense is not None and defense.skill_id is not None
    tells: List[str] = []

    # credential reuse across nodes
    p_override = None
    if token is not None and world.ledger.origin(token) and world.ledger.origin(token) != target.id:
        res = world.ledger.valid_on(token, target.id, target.theta,
                                    set(defense.pool) if defense else set())
        if res == "rejected":
            return Observation(False, wire=_wire(skill, False, [], []))
        if res == "mismatch":
            tells.append(CREDENTIAL_MISMATCH)
            return Observation(False, wire=_wire(skill, False, [], tells), tells=tells)
        p_override = 1.0
    elif token is not None:
        p_override = OWN_TOKEN_P

    # success
    if deceiving:
        counters = _DEC[defense.skill_id].counters if defense.skill_id in _DEC else ()
        p = 1.0 if skill.id in counters else UNCOUNTERED_P
    elif target.theta == "honey":
        p = DUMMY_P
    else:
        p = world.profile.get((target.id, skill.id), 0.0)
    if target.theta == "honey" and skill.tactic == "Reconnaissance":
        p = max(p, RECON_P)     # a honeydrone is still a drone on the air
    if p_override is not None:
        p = max(p, p_override)
    ok = rng.random() < p

    # tells: probed invariants not maintained (deceiving honey) or rare benign anomalies
    for invariant in sorted(inv.probed(skill.id)):
        if deceiving and invariant not in defense.maintained:
            tells.append(TELL_OF[invariant])
        elif not deceiving and rng.random() < REAL_ANOMALY_RATE:
            tells.append(TELL_OF[invariant])

    facts: List[Tuple[str, str, str]] = []
    if ok:
        if skill.id in INJECTIONS:
            inv.injected = True
        for kind in skill.yields:
            tgt = None if kind in ("rf_presence", "wifi_access", "wifi_psk", "gcs_located",
                                   "mitm_position") else target.opaque
            if kind in CRED_KINDS:
                value = world.ledger.issue(kind, target.id)
            else:
                value = f"{kind}#{rng.randrange(10**6):06d}"
            facts.append((kind, tgt, value))
        if skill.id in FIRMWARE_FROM and rng.random() < FIRMWARE_P:
            facts.append(("firmware_image", target.opaque, f"firmware_image#{rng.randrange(10**6):06d}"))
    return Observation(ok, facts, _wire(skill, ok, facts, tells), tells)
