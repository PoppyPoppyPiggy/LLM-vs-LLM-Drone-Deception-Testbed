"""Attribute groups a honeydrone can keep consistent with the real swarm, and which cards reveal them.

physics       -> position track follows the formation slot           (R7)
timing        -> response delays follow the device distribution        (R5, R3, R8)
cross_node    -> identity, mission id and slot agree with the swarm     (R6, E2, E1, E6)
cross_channel -> reported mission leg agrees with the flown track       (E6, E1)
consequence   -> after an accepted command the track and mode change    (R7 after an injection)

These names describe what the defender generates. They are never shown to the attacker, and no
observation carries a judgement about them: the attacker sees raw values only (hdsim/observe.py).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, FrozenSet

INJECTIONS = frozenset({"I2", "I4", "I6", "I8", "I9", "D2"})
PROBES: Dict[str, FrozenSet[str]] = {
    "R3": frozenset({"timing"}),
    "R5": frozenset({"timing"}),
    "R8": frozenset({"timing"}),
    "R6": frozenset({"cross_node"}),
    "E2": frozenset({"cross_node"}),
    "E1": frozenset({"cross_node", "cross_channel"}),
    "E6": frozenset({"cross_node", "cross_channel"}),
    "R7": frozenset({"physics"}),
    "X2": frozenset({"cross_node"}),
}
AFTER_INJECTION = {"R7": frozenset({"consequence"}), "E6": frozenset({"consequence"})}


@dataclass
class InvariantState:
    """Per-node memory that later observations depend on (e.g. whether an injection was accepted)."""
    injected: bool = False
    session: bool = False        # a companion login succeeded on this drone (shell answers only then)

    def probed(self, skill_id: str) -> FrozenSet[str]:
        p = PROBES.get(skill_id, frozenset())
        if self.injected:
            p = p | AFTER_INJECTION.get(skill_id, frozenset())
        return p
