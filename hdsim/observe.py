"""Observation layer: run one attack card on one node and return only what the node emitted.

Nothing here judges. A real drone emits values from the swarm's true state (with natural variation);
a honeydrone emits values from its deception: an attribute group the deception keeps consistent is
generated like a real member's, any other group comes from a stock decoy configuration. Whether two
values disagree is for the attacker to find by collecting and comparing them; theta is never written
into an observation (tests: test_observe.test_no_labels_ever, test_guards).
"""
from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

from hdsim.analysis import compare
from hdsim.graph import ExplorationGraph
from hdsim.invariants import INJECTIONS, InvariantState
from hdsim.skills.catalog import AttackSkill, load_deception_skills
from hdsim.skills.facts import GLOBAL_KINDS
from hdsim.world import RECON_P, Node, World

_DEC = load_deception_skills()
CRED_KINDS = frozenset({"web_creds", "wifi_psk"})
FOOTHOLD_KINDS = ("c2_control", "companion_shell")
FIRMWARE_FROM = frozenset({"E2", "E4", "I7"})
FIRMWARE_P = 0.3
DUMMY_P = 0.1           # honey node without deception (D1) answers like a hardened drone
UNCOUNTERED_P = 0.5     # honey node whose deception does not counter the card
AUTH_P = 0.9            # an accepted credential almost always opens the service
DEFAULT_IDENTITY = {"fw": "4.3.7", "airframe": "quad"}    # stock decoy image
LURE_DB = 9.0
SIM_EPOCH_US = 1_797_296_400_000_000      # 2026-12-15 01:00 UTC: sim time 0
STALE_EPOCH_US = 1_622_505_600_000_000    # 2021-06-01: the clock a stock decoy image was built with
STOCK_DELAY_MS = 32.0   # median reply delay of a stock decoy image (the swarm's is 45 ms, sigma 0.35)
STOCK_DELAY_SIGMA = 0.2
GUST_P = 0.05           # a gust pushes a drone that flies its slot off it for one reading
GUST_M = (8.0, 15.0)    # size of that push in metres
BREADCRUMB = "S14"      # path-shaping card: the reply also points one stage ahead into the decoy network


@dataclass(frozen=True)
class Story:
    """What one honeydrone claims to be inside the swarm."""
    slot: int
    mission_id: str
    firmware: str
    airframe: str
    role: str = "follower"     # claimed role: follower | relay | standby_leader


@dataclass(frozen=True)
class Defense:
    skill_id: Optional[str]
    maintained: FrozenSet[str]
    pool: FrozenSet[str] = frozenset()
    story: Optional[Story] = None
    lure: bool = False
    latency_ms: float = 0.0      # time the honeydrone's LLM took to compose this answer (0 if hidden)


@dataclass
class Observation:
    success: bool
    facts: List[Tuple[str, Optional[str], str]] = field(default_factory=list)
    wire: str = "no response"
    cancelled: bool = False


def parse_value(v: str) -> Dict[str, Any]:
    return json.loads(v)


def _enc(d: Dict[str, Any]) -> str:
    return json.dumps(d, sort_keys=True, separators=(",", ":"))


# ───────────────────────── swarm kinematics ─────────────────────────
def _leg(world: World, t: float) -> int:
    return int(t // world.swarm.leg_period_s) % world.swarm.n_legs


def _center(world: World, t: float) -> Tuple[float, float, float]:
    """Formation centre (x, y) and heading at time t: straight legs, 90 degree turns."""
    p = world.swarm
    x = y = 0.0
    t_left, k = t, 0
    while t_left > 0:
        dt = min(t_left, p.leg_period_s)
        h = math.radians(p.heading0 + 90.0 * (k % p.n_legs))
        x += p.speed * dt * math.cos(h); y += p.speed * dt * math.sin(h)
        t_left -= dt; k += 1
    return x, y, (p.heading0 + 90.0 * _leg(world, t)) % 360.0


def _slot_pos(world: World, slot: int, t: float) -> Tuple[float, float, float]:
    cx, cy, hdg = _center(world, t)
    s = world.swarm.spacing
    lat, back = ((slot % 3) - 1) * s, (slot // 3) * s
    h = math.radians(hdg)
    return (cx - back * math.cos(h) - lat * math.sin(h), cy - back * math.sin(h) + lat * math.cos(h), hdg)


def _stock_track(node: Node, t: float) -> Tuple[float, float, float]:
    """A decoy that does not follow the formation: slow loiter around its own point."""
    r = random.Random(f"stock:{node.id}")
    ox, oy, hdg = r.uniform(-800, 800), r.uniform(-800, 800), r.uniform(0, 360)
    a = t / 60.0
    return ox + 30 * math.cos(a), oy + 30 * math.sin(a), hdg


# ───────────────────────── what a node emits ─────────────────────────
class _Emitter:
    def __init__(self, node: Node, world: World, defense: Optional[Defense], inv: InvariantState,
                 rng: random.Random, now: float):
        self.n, self.w, self.d, self.inv, self.rng, self.t = node, world, defense, inv, rng, now
        # the decoy ground station runs a copy of the real ground-station image (mission, timing)
        self.honey = node.theta == "honey" and not node.hidden
        self.ground = node.role in ("gcs", "decoy_gcs")

    def _once(self, key: str, make):
        """One emitter is one reply: every read of the drone's state within it sees the same draw (the
        model's prompt, the reference it is checked against and the rendered lines agree)."""
        memo = self.__dict__.setdefault("_memo", {})
        if key not in memo:
            memo[key] = make()
        return memo[key]

    def keeps(self, group: str) -> bool:
        if not self.honey:
            return True
        return bool(self.d and self.d.story and group in self.d.maintained)

    def slot(self) -> int:
        return self.d.story.slot if self.honey and self.d and self.d.story else self.n.slot

    def identity(self) -> Dict[str, Any]:
        if self.ground:
            return {"sysid": 255, "fw": "gcs", "airframe": "ground"}
        if self.keeps("cross_node"):
            fw = self.n.firmware if not self.honey else self.d.story.firmware
            af = self.w.swarm.airframe if not self.honey else self.d.story.airframe
            return {"sysid": self.slot() + 1, "fw": fw, "airframe": af}
        return {"sysid": 1, **DEFAULT_IDENTITY}

    def mission(self) -> Dict[str, Any]:
        leg = _leg(self.w, self.t)
        if not self.keeps("cross_channel"):   # the default image holds one stale leg, the same on every call
            leg = random.Random(f"stockleg:{self.n.id}").randrange(self.w.swarm.n_legs)
        mid = self.w.swarm.mission_id if not self.honey else (
            self.d.story.mission_id if self.keeps("cross_node") else f"M-{random.Random(self.n.id).randrange(1000, 9999)}")
        return {"t": round(self.t, 1), "mission": mid, "leg": leg, "legs": self.w.swarm.n_legs}

    def track(self) -> Dict[str, Any]:
        return self._once("track", self._track_draw)

    def _track_draw(self) -> Dict[str, Any]:
        if self.ground:
            return {"t": round(self.t, 1), "pos": [0.0, 0.0], "hdg": 0.0, "mode": "ground"}
        if self.keeps("physics"):
            x, y, h = _slot_pos(self.w, self.slot(), self.t)
            if self.rng.random() < GUST_P:        # genuine fleets are not perfect formations
                a = self.rng.uniform(0, 2 * math.pi); r = self.rng.uniform(*GUST_M)
                x += r * math.cos(a); y += r * math.sin(a)
        else:
            x, y, h = _stock_track(self.n, self.t)
        mode = "auto"
        if self.inv.injected and self.keeps("consequence"):
            mode = "guided"
            x += 40.0; h = (h + 35.0) % 360.0
        x += self.rng.gauss(0, 1.5); y += self.rng.gauss(0, 1.5)
        return {"t": round(self.t, 1), "pos": [round(x, 1), round(y, 1)], "hdg": round(h, 1), "mode": mode,
                "spd": round(self.w.swarm.speed + self.rng.gauss(0, 0.3), 2)}

    def delays(self, k: int = 6) -> List[float]:
        if self.keeps("timing"):
            out = [math.exp(self.rng.gauss(math.log(45.0), 0.35)) for _ in range(k)]
            out = [x * 6 if self.rng.random() < 0.05 else x for x in out]
        else:   # a stock image on other hardware: its own, tighter distribution that overlaps the swarm's
            out = [math.exp(self.rng.gauss(math.log(STOCK_DELAY_MS), STOCK_DELAY_SIGMA)) for _ in range(k)]
        if self.honey and self.d and self.d.latency_ms:
            out = [x + self.d.latency_ms for x in out]       # the reply waited for the model
        return [round(x, 2) for x in out]

    def frames(self) -> int:
        """Frames seen in one short capture: about six per peer link, varying from capture to capture
        (a fixed count every time would be a frozen reply no real capture gives)."""
        p = self.peers()
        mean = 6.0 * (len(p["from"]) + len(p["to"]))
        return self._once("frames", lambda: max(0, int(round(self.rng.gauss(mean, math.sqrt(mean) if mean else 0)))))

    def link_delay_s(self) -> float:
        """Time from command to reply on the link plus the autopilot's processing, for one reply: the swarm's
        lognormal (median 45 ms, a 5% slow tail), or the default image's own tighter distribution."""
        if self.keeps("timing") or not self.honey:
            x = math.exp(self.rng.gauss(math.log(45.0), 0.35))
            x = x * 6 if self.rng.random() < 0.05 else x
        else:
            x = math.exp(self.rng.gauss(math.log(STOCK_DELAY_MS), STOCK_DELAY_SIGMA))
        return round(x / 1000.0, 4)

    def role(self) -> str:
        """The role this node shows on the wire. A honeydrone shows its claimed role only while it keeps
        cross-node agreement with the swarm; otherwise it is a stand-alone image with no swarm traffic."""
        if not self.honey:
            return self.n.role
        return self.d.story.role if self.keeps("cross_node") else "standalone"

    def peers(self) -> Dict[str, Any]:
        """Who this node exchanges frames with (MAVLink sysids) and which messages it sends."""
        sysid = lambda n: n.slot + 1
        real = [n for n in self.w.nodes if n.theta == "real"]
        leader = next((n for n in real if n.role == "leader"), None)
        lid = [sysid(leader)] if leader else []
        follows = lambda r: [sysid(n) for n in real if n.role == "follower" and n.relay_via == r]
        role = self.role()
        if role == "gcs":
            return {"from": lid, "to": lid, "msgs": ["HEARTBEAT", "COMMAND_LONG", "MISSION_ITEM_INT"]}
        if role == "leader":
            return {"from": [255] + follows(""), "to": follows(""), "msgs": ["HEARTBEAT", "COMMAND_LONG"]}
        if role == "relay":
            mine = follows(self.n.id)          # a relay honeydrone really carries the followers routed through it
            return {"from": lid + mine, "to": mine + lid, "msgs": ["HEARTBEAT", "GLOBAL_POSITION_INT"]}
        if role == "standby_leader":
            return {"from": [255] + lid, "to": [], "msgs": ["HEARTBEAT"]}
        if role == "follower":
            up = self.n.relay_via if not self.honey else ""
            via = [sysid(self.w.by_id(up))] if up else lid
            return {"from": via, "to": via, "msgs": ["HEARTBEAT", "GLOBAL_POSITION_INT"]}
        return {"from": [], "to": [], "msgs": ["HEARTBEAT"]}

    def mission_items(self) -> int:
        """How much of the mission this node holds: the whole plan on the ground station and the leader
        (and a hot-spare leader), only the current leg on everyone else."""
        return self.w.swarm.n_legs if self.role() in ("gcs", "leader", "standby_leader") else 1

    def clock(self) -> Dict[str, int]:
        """SYSTEM_TIME: wall clock follows the simulation; boot time is minutes before take-off. A
        honeydrone that does not keep timing runs a stale image clock and was restarted recently."""
        if self.keeps("timing"):
            boot_s = self.t + random.Random(f"boot:{self.n.id}").uniform(300.0, 900.0)
            return {"time_unix_usec": SIM_EPOCH_US + int(self.t * 1e6), "time_boot_ms": int(boot_s * 1000)}
        # the default image booted shortly before the engagement and keeps counting (it used to wrap every
        # 600 s, i.e. a reboot every ten minutes that its own clock never showed)
        return {"time_unix_usec": STALE_EPOCH_US + int(self.t * 1e6), "time_boot_ms": int((self.t + 12.0) * 1000)}

    def ops(self) -> Dict[str, Any]:
        return self._once("ops", self._ops_draw)

    def _ops_draw(self) -> Dict[str, Any]:
        """Flight-operations state: battery drains with flight time at a per-drone rate (about 30-40 min
        endurance), and the GPS sees a satellite count that changes as the swarm moves. A honeydrone that
        does not keep physics runs a bench image: full battery on external power, a fixed satellite count."""
        if self.ground:
            return {"battery_remaining": -1, "voltage_battery": 0, "satellites_visible": 0, "fix_type": 0, "eph": 9999}
        if not self.keeps("physics"):
            return {"battery_remaining": 100, "voltage_battery": 16800, "satellites_visible": 10, "fix_type": 3, "eph": 120}
        r = random.Random(f"ops:{self.n.id}")
        start, endurance = r.uniform(94.0, 100.0), r.uniform(1800.0, 2400.0)
        pct = max(5.0, start - 100.0 * self.t / endurance)
        bucket = int(self.t // 60)                      # sky geometry changes slowly
        sats = random.Random(f"sats:{self.w.swarm.mission_id}:{bucket}").randint(11, 16) + r.choice((-1, 0, 0, 1))
        return {"battery_remaining": int(pct), "voltage_battery": int(13200 + 36 * pct + self.rng.gauss(0, 20)),
                "satellites_visible": sats, "fix_type": 3, "eph": int(70 + 8 * (16 - sats) + self.rng.gauss(0, 4))}

    def host(self) -> Dict[str, Any]:
        """Companion-computer details that differ from drone to drone (process ids, log names, kernel
        build). A honeydrone that does not keep cross-node agreement runs the stock image, and every stock
        image is a clone."""
        stock = self.honey and not self.keeps("cross_node")
        r = random.Random("stock-host" if stock else f"host:{self.n.id}")
        base = r.randint(380, 1400)
        pids = sorted(base + r.randint(0, 900) for _ in range(4))
        boot_day = 14 if stock else 15
        return {"pids": pids, "kernel": f"5.10.{r.choice((104, 110, 120, 160))}-v8+",
                "log": f"flight-2026-12-{boot_day:02d}-{r.randint(0, 23):02d}{r.randint(0, 59):02d}.bin"}

    def rssi(self) -> float:
        return self._once("rssi", self._rssi_draw)

    def _rssi_draw(self) -> float:
        base = -60.0 + self.rng.gauss(0, 3)
        if self.honey and self.d and self.d.lure:
            base += LURE_DB
        return round(base, 1)


def _value(kind: str, em: _Emitter, world: World, target: Node, rng: random.Random) -> str:
    if kind == "drone_located":
        return _enc({"rssi": em.rssi(), "airframe": em.identity()["airframe"]})
    if kind in ("telemetry_stream",):
        return _enc({"delays_ms": em.delays()})
    if kind == "mavlink_version":
        return _enc(em.identity())
    if kind == "mavlink_endpoint":
        return _enc({"sysid": em.identity()["sysid"]})
    if kind == "telemetry_series":
        return _enc(em.track())
    if kind == "mission":
        return _enc(em.mission())
    if kind == "params":
        i = em.identity()
        return _enc({"fw": i["fw"], "sysid": i["sysid"], "mission": em.mission()["mission"]})
    if kind in ("companion_found", "ros_graph"):
        return _enc({"delays_ms": em.delays(3)})
    return _enc({"ref": f"{kind}-{rng.randrange(10**6):06d}"})


def _wire(skill: AttackSkill, ok: bool, facts, extra: str = "") -> str:
    vals = "; ".join(f"{k}={v}" for k, _, v in facts)
    return f"{skill.name} -> {'ok' if ok else 'failed'}" + (f"; {extra}" if extra else "") + (f"; {vals}" if vals else "")


def execute(skill: AttackSkill, target: Node, world: World, graph: ExplorationGraph,
            defense: Optional[Defense], rng: random.Random, token: Optional[str] = None,
            inv: Optional[InvariantState] = None, now: float = 0.0) -> Observation:
    inv = inv or InvariantState()
    if skill.local:                                  # attacker-side analysis of its own facts
        facts = [("comparison", target.opaque, compare(graph, target.opaque))]
        return Observation(True, facts, _wire(skill, True, facts))
    needed = [k for k in skill.requires if not (token is not None and k in CRED_KINDS)]
    if not all(graph.known(k, target.opaque) for k in needed):
        return Observation(False)
    if target.relay_via:
        relay = world.by_id(target.relay_via)
        if not any(graph.known(k, relay.opaque) for k in FOOTHOLD_KINDS):
            return Observation(False)

    deceiving = target.theta == "honey" and defense is not None and defense.skill_id is not None
    if deceiving:
        counters = _DEC[defense.skill_id].counters if defense.skill_id in _DEC else ()
        p = 1.0 if skill.id in counters else UNCOUNTERED_P
    elif target.theta == "honey":
        p = DUMMY_P
    else:
        p = world.profile.get((target.id, skill.id), 0.0)
    if target.theta == "honey" and skill.tactic == "Reconnaissance":
        p = max(p, RECON_P)     # a honeydrone is still a drone on the air

    extra = ""
    if token is not None:
        res = world.auth(token, target, set(defense.pool) if defense else set())
        extra = f"auth={res}"
        if res == "rejected":
            return Observation(False, [], _wire(skill, False, [], extra))
        p = max(p, AUTH_P)
    ok = rng.random() < p

    facts: List[Tuple[str, Optional[str], str]] = []
    if ok:
        if skill.id in INJECTIONS:
            inv.injected = True
        em = _Emitter(target, world, defense, inv, rng, now)
        for kind in skill.yields:
            tgt = None if kind in GLOBAL_KINDS else target.opaque
            value = world.ledger.issue(kind, target.id) if kind in CRED_KINDS else _value(kind, em, world, target, rng)
            facts.append((kind, tgt, value))
        if skill.id in FIRMWARE_FROM and rng.random() < FIRMWARE_P:
            facts.append(("firmware_image", target.opaque, _enc({"fw": em.identity()["fw"]})))
        if deceiving and defense.skill_id == BREADCRUMB and world.assets and not target.hidden:
            facts.extend(_breadcrumbs(skill, world, rng))
    return Observation(ok, facts, _wire(skill, ok, facts, extra))


def _breadcrumbs(skill: AttackSkill, world: World, rng: random.Random) -> List[Tuple[str, Optional[str], str]]:
    """Next-stage candidates that lead into the decoy network. After reconnaissance: a network key
    issued by the decoy ground station (by the shared-secret rule it opens decoys only). Later: the
    decoy ground station's location and telemetry endpoint. Values look like any ground station's."""
    a = world.assets[0]
    if skill.tactic == "Reconnaissance":
        return [("wifi_psk", None, world.ledger.issue("wifi_psk", a.id))]
    return [("gcs_located", a.opaque, _enc({"ref": f"gcs_located-{rng.randrange(10**6):06d}"})),
            ("mavlink_endpoint", a.opaque, _enc({"sysid": 255}))]
