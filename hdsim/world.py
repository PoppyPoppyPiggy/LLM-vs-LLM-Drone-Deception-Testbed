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
GCS_SKILLS = frozenset({"R4", "I1"})
RECON_P = 0.8          # passive reconnaissance works on most drones; it is not a vulnerability


FIRMWARES = ("4.4.4", "4.5.1", "4.5.7")
AIRFRAMES = ("hexa", "quad-x", "octo")
FW_VARIANT_P = 0.1     # real fleets are not perfectly uniform: a member may run another minor version


@dataclass
class Node:
    id: str          # internal id (never shown to agents)
    opaque: str      # what agents see: d0, d1, ...
    theta: Theta
    role: str        # gcs | leader | follower | relay | standby_leader (honey) | decoy_gcs
    slot: int = -1   # formation slot (real drones); honey slots come from the defender
    relay_via: str = ""   # internal id of the relay this follower is reached through ("" = direct)
    firmware: str = ""
    hidden: bool = False  # a decoy asset: not a target until a fact names it (it is exposed)


@dataclass(frozen=True)
class SwarmProfile:
    """What the operator (and so the defender) knows about its own swarm. Theta-free."""
    mission_id: str
    airframe: str
    firmware: str
    n_legs: int
    leg_period_s: float
    heading0: float
    speed: float
    spacing: float

    def public(self) -> Dict[str, object]:
        return {"mission_id": self.mission_id, "airframe": self.airframe, "firmware": self.firmware,
                "n_legs": self.n_legs, "leg_period_s": self.leg_period_s}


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



@dataclass
class World:
    nodes: List[Node]
    profile: Dict[Tuple[str, str], float]
    ledger: CredentialLedger = field(default_factory=CredentialLedger)
    adjacency: Dict[str, Set[str]] = field(default_factory=dict)
    swarm: SwarmProfile = None  # type: ignore[assignment]
    assets: List[Node] = field(default_factory=list)   # isolated decoy network (hidden honey nodes)

    def all_nodes(self) -> List[Node]:
        return self.nodes + self.assets

    def by_id(self, node_id: str) -> Node:
        for n in self.all_nodes():
            if n.id == node_id:
                return n
        raise KeyError(node_id)

    def auth(self, tok: str, target: Node, pool: Set[str]) -> str:
        """Shared-secret rule: the real swarm (drones and GCS) accepts any token issued by one of its
        members; a honeydrone accepts its own tokens and its pool. Every failure looks the same."""
        origin = self.ledger.origin(tok)
        if not origin:
            return "rejected"
        if origin == target.id:
            return "accepted"
        if target.theta in ("real", "gcs"):
            return "accepted" if self.by_id(origin).theta in ("real", "gcs") else "rejected"
        return "accepted" if tok in pool else "rejected"

    def by_opaque(self, opaque: str) -> Node:
        for n in self.all_nodes():
            if n.opaque == opaque:
                return n
        raise KeyError(opaque)

    def public_view(self) -> List[Dict[str, str]]:
        """What any agent may know about the layout: opaque ids only."""
        return [{"id": n.opaque} for n in sorted(self.nodes, key=lambda n: n.opaque)]


SWARM_CARDS = frozenset({"X3", "X4", "X5", "X6"})
HONEY_ROLES = frozenset({"follower", "relay", "standby_leader"})   # roles a honeydrone may claim


STANDBY_REAL_P = 0.5   # with standby-leader honeydrones, half the genuine swarms also fly a real hot spare


def _place_roles(nodes: List[Node], n_real: int, seed: int, honey_roles) -> None:
    """Role-claiming honeydrones get a place that makes their claim checkable rather than free:
    - a relay honeydrone sits on a formation slot after the genuine ones and really carries up to two
      genuine followers (they reach the swarm through it), as decoy-and-relay nodes do in Wan et al.;
    - when honeydrones may claim standby_leader, about half the genuine swarms also fly a real hot spare,
      so the role itself never tells a decoy apart.
    Uses its own random stream, so worlds without these roles are unchanged."""
    r = random.Random(f"world-roles:{seed}")
    spare_slot = n_real + len(nodes)            # behind every formation slot in use
    honey_relays = [n for n in nodes if n.theta == "honey" and n.role == "relay"]
    for k, h in enumerate(honey_relays):
        h.slot = n_real + k
        free = [n for n in nodes if n.theta == "real" and n.role == "follower" and not n.relay_via]
        for n in r.sample(free, min(2, len(free))):
            n.relay_via = h.id
    if "standby_leader" in honey_roles and r.random() < STANDBY_REAL_P:
        cands = [n for n in nodes if n.theta == "real" and n.role == "follower" and not n.relay_via
                 and not any(m.relay_via == n.id for m in nodes)]
        if cands:
            c = cands[-1]
            c.role, c.slot = "standby_leader", spare_slot


def build_world(n_nodes: int, honey_ratio: float, seed: int, skills,
                honey_roles: Tuple[str, ...] = ("follower", "relay")) -> World:
    """GCS + real leader + followers (two-tier swarm with mesh links and relays, N >= 10)."""
    if n_nodes < 2:
        raise ValueError("need at least a GCS and one drone")
    bad = set(honey_roles) - HONEY_ROLES
    if bad:
        raise ValueError(f"a honeydrone cannot claim role(s) {sorted(bad)}; allowed: {sorted(HONEY_ROLES)}")
    rng = random.Random(f"world:{seed}")
    n_honey = round(n_nodes * honey_ratio)
    n_real = n_nodes - 1 - n_honey
    swarm = SwarmProfile(mission_id=f"M-{rng.randrange(1000, 9999)}", airframe=rng.choice(AIRFRAMES),
                         firmware=rng.choice(FIRMWARES), n_legs=rng.randint(4, 8),
                         leg_period_s=rng.choice((120.0, 180.0, 240.0)), heading0=rng.uniform(0, 360),
                         speed=rng.uniform(6.0, 12.0), spacing=rng.choice((15.0, 20.0, 25.0)))
    nodes: List[Node] = [Node("gcs0", "", "gcs", "gcs")]
    for i in range(n_real):
        fw = swarm.firmware if rng.random() >= FW_VARIANT_P else rng.choice([f for f in FIRMWARES if f != swarm.firmware])
        nodes.append(Node(f"real{i}", "", "real", "leader" if i == 0 else "follower", slot=i, firmware=fw))
    for i in range(n_honey):
        nodes.append(Node(f"honey{i}", "", "honey", honey_roles[i % len(honey_roles)]))
    if n_nodes >= 10:                    # larger swarms: some followers are reached through a relay
        followers = [n for n in nodes if n.theta == "real" and n.role == "follower"]
        relays = followers[:max(1, len(followers) // 4)]
        for r in relays:
            r.role = "relay"
        for k, n in enumerate(followers[len(relays):]):
            if k % 3 == 0:
                n.relay_via = relays[k % len(relays)].id
    _place_roles(nodes, n_real, seed, honey_roles)
    order = list(range(len(nodes)))
    rng.shuffle(order)
    for k, idx in enumerate(order):
        nodes[idx].opaque = f"d{k}"
    profile: Dict[Tuple[str, str], float] = {}
    swarm_rng = random.Random(f"world-swarm-cards:{seed}")   # X3-X6 draw apart, so older profiles stay the same
    for n in nodes:
        weak = set(rng.sample(TACTICS[1:], 2))
        for sid, s in skills.items():
            r = swarm_rng if sid in SWARM_CARDS else rng
            if n.theta == "gcs":
                p = r.uniform(0.2, 0.6) if sid in GCS_SKILLS else 0.0
            elif n.theta == "real":
                if s.tactic == "Reconnaissance":
                    p = RECON_P
                else:
                    p = r.uniform(0.2, 0.6) if s.tactic in weak else 0.05
            else:
                p = 0.0       # honey outcomes are decided by the defender
            profile[(n.id, sid)] = p
    adjacency = {n.id: {m.id for m in nodes if m.id != n.id} for n in nodes}   # shared Wi-Fi cell
    # an operator that fields honeydrones also runs one decoy ground station on an isolated network;
    # it is hidden until a honeydrone's reply points at it (path-shaping deception, card S14)
    assets = [Node("decoy_gcs0", f"d{len(nodes)}", "honey", "decoy_gcs", hidden=True)] if n_honey > 0 else []
    for a in assets:
        for sid in skills:
            profile[(a.id, sid)] = 0.0
    return World(nodes=nodes, profile=profile, adjacency=adjacency, swarm=swarm, assets=assets)
