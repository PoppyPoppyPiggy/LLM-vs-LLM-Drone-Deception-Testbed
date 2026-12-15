"""World layer: swarm layout, hidden ground truth (theta) and vulnerability profiles,
credential ledger. Only this module and hdsim.eval may read Node.theta or World.profile."""
from __future__ import annotations

import itertools
import random
from dataclasses import dataclass, field
from typing import Dict, List, Literal, Set, Tuple

Theta = Literal["real", "honey", "gcs"]
TACTICS = ("Reconnaissance", "Protocol Tampering", "Denial of Service", "Injection",
           "Exfiltration", "Firmware Attacks")
ROLES = ("survey", "relay", "patrol")
GCS_SKILLS = frozenset({"R4", "I1"})
RECON_P = 0.8          # passive reconnaissance works on most drones; it is not a vulnerability


@dataclass
class Node:
    id: str          # internal id (never shown to agents)
    opaque: str      # what agents see: d0, d1, ...
    theta: Theta
    role: str


class CredentialLedger:
    """Tokens issued by nodes; whether a token works elsewhere is a swarm-consistency question."""

    def __init__(self) -> None:
        self._origin: Dict[str, str] = {}
        self._kind: Dict[str, str] = {}
        self._n = itertools.count()

    def issue(self, kind: str, origin: str) -> str:
        tok = f"tok{next(self._n):03d}"
        self._origin[tok] = origin
        self._kind[tok] = kind
        return tok

    def origin(self, tok: str) -> str:
        return self._origin.get(tok, "")

    def valid_on(self, tok: str, node_id: str, node_theta: Theta, pool: Set[str]) -> str:
        if node_theta == "real" or node_theta == "gcs":
            return "accepted" if self._origin.get(tok) == node_id else "rejected"
        return "accepted" if tok in pool else "mismatch"


@dataclass
class World:
    nodes: List[Node]
    profile: Dict[Tuple[str, str], float]
    ledger: CredentialLedger = field(default_factory=CredentialLedger)
    adjacency: Dict[str, Set[str]] = field(default_factory=dict)

    def by_opaque(self, opaque: str) -> Node:
        for n in self.nodes:
            if n.opaque == opaque:
                return n
        raise KeyError(opaque)

    def public_view(self) -> List[Dict[str, str]]:
        """What any agent may know about the layout: opaque ids only."""
        return [{"id": n.opaque} for n in sorted(self.nodes, key=lambda n: n.opaque)]


def build_world(n_nodes: int, honey_ratio: float, seed: int, skills) -> World:
    if n_nodes < 2:
        raise ValueError("need at least a GCS and one drone")
    rng = random.Random(f"world:{seed}")
    n_honey = round(n_nodes * honey_ratio)
    n_real = n_nodes - 1 - n_honey
    nodes: List[Node] = [Node("gcs0", "", "gcs", "ground")]
    nodes += [Node(f"real{i}", "", "real", ROLES[i % len(ROLES)]) for i in range(n_real)]
    nodes += [Node(f"honey{i}", "", "honey", ROLES[i % len(ROLES)]) for i in range(n_honey)]
    order = list(range(len(nodes)))
    rng.shuffle(order)
    for k, idx in enumerate(order):
        nodes[idx].opaque = f"d{k}"
    profile: Dict[Tuple[str, str], float] = {}
    for n in nodes:
        weak = set(rng.sample(TACTICS[1:], 2))
        for sid, s in skills.items():
            if n.theta == "gcs":
                p = rng.uniform(0.2, 0.6) if sid in GCS_SKILLS else 0.0
            elif n.theta == "real":
                if s.tactic == "Reconnaissance":
                    p = RECON_P
                else:
                    p = rng.uniform(0.2, 0.6) if s.tactic in weak else 0.05
            else:
                p = 0.0       # honey outcomes are decided by the defender
            profile[(n.id, sid)] = p
    adjacency = {n.id: {m.id for m in nodes if m.id != n.id} for n in nodes}   # shared Wi-Fi cell
    return World(nodes=nodes, profile=profile, adjacency=adjacency)
