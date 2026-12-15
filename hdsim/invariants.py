"""Consistency invariants that a deceptive node can break, and which attack skills probe them.

A tell (anomaly) is produced only when an attack skill probes an invariant that the
honeydrone's current deception does not maintain. Real nodes break no invariant but show
benign anomalies at a small rate, so a tell is evidence, not proof.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, FrozenSet

TELL_OF: Dict[str, str] = {
    "physics": "kinematics_inconsistent",
    "timing": "timing_too_regular",
    "cross_channel": "channel_mismatch",
    "cross_node": "swarm_inconsistent",
    "consequence": "no_effect_observed",
}
CREDENTIAL_MISMATCH = "credential_mismatch"
REAL_ANOMALY_RATE = 0.05        # per probed invariant on a node that keeps all invariants

INJECTIONS = frozenset({"I2", "I4", "I6", "I8", "I9", "D2"})
PROBES: Dict[str, FrozenSet[str]] = {
    "R3": frozenset({"timing"}),
    "R5": frozenset({"timing"}),
    "R6": frozenset({"cross_node"}),
    "R7": frozenset({"physics", "timing"}),
    "R8": frozenset({"timing"}),
    "E1": frozenset({"cross_channel"}),
    "E5": frozenset({"cross_channel"}),
    "E6": frozenset({"cross_channel"}),
    "E7": frozenset({"cross_channel"}),
    "I10": frozenset({"cross_channel"}),
    "D5": frozenset({"cross_channel"}),
    "D3": frozenset({"consequence"}),
    "D4": frozenset({"consequence"}),
    "D6": frozenset({"consequence"}),
    "D7": frozenset({"consequence"}),
    "I3": frozenset({"consequence"}),
    "W2": frozenset({"cross_node"}),
}
# after an apparently successful injection, watching telemetry or the mission checks its effect
AFTER_INJECTION = {"R7": frozenset({"cross_channel", "consequence"}),
                   "E6": frozenset({"consequence"})}


@dataclass
class InvariantState:
    """Per-node memory the probes depend on (e.g. whether an injection 'succeeded')."""
    injected: bool = False

    def probed(self, skill_id: str) -> FrozenSet[str]:
        p = PROBES.get(skill_id, frozenset())
        if self.injected:
            p = p | AFTER_INJECTION.get(skill_id, frozenset())
        return p
