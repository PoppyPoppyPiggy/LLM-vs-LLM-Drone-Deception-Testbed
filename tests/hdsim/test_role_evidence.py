"""Role from protocol evidence (PC review of r8/r9: the 7B analyst called 1010 of 1108 drones follower and
never a ground station, so goals gated on a believed ground station or leader stayed open in all 25
episodes). A drone's role is read from what its replies show, attacker-visible only; the analyst's word is
used only where the replies show nothing."""
import random
import unittest

from hdsim.agents.base import Blackboard
from hdsim.console import parse_command, render_response, role_from_replies
from hdsim.graph import ExplorationGraph
from hdsim.invariants import InvariantState
from hdsim.observe import _Emitter
from hdsim.skills.catalog import load_attack_skills
from hdsim.world import build_world

SK = load_attack_skills()
CMDS = ("mav HEARTBEAT", "wifi sniff m", "mav MISSION_REQUEST_LIST")


class RoleEvidenceTest(unittest.TestCase):
    def _replies(self, node, w):
        em = _Emitter(node, w, None, InvariantState(), random.Random(1), 200.0)
        return [render_response(parse_command(c), node, em, w, random.Random(1)) for c in CMDS]

    def test_genuine_roles_are_read_from_replies(self):
        want = {"gcs": "ground_station", "leader": "leader", "follower": "follower", "relay": "relay"}
        for seed in range(6):
            w = build_world(10, 0.3, seed, SK)
            for n in w.nodes:
                if n.theta in ("real", "gcs") and n.role in want:
                    self.assertEqual(role_from_replies(self._replies(n, w)), want[n.role], (seed, n.role))

    def test_no_evidence_gives_none(self):
        self.assertIsNone(role_from_replies(["SYSTEM_TIME {time_unix_usec: 1, time_boot_ms: 2}"]))

    def test_blackboard_role_prefers_evidence(self):
        bb = Blackboard(graph=ExplorationGraph(), targets=["d1"])
        bb.believe("d1", 1.0, "follower")
        bb.remember("d1", "mav HEARTBEAT", "HEARTBEAT {type: GCS, autopilot: INVALID, system_status: ACTIVE, sysid: 255}", 2.0)
        self.assertEqual(bb.role_for("d1"), "ground_station")
        bb2 = Blackboard(graph=ExplorationGraph(), targets=["d2"])
        bb2.believe("d2", 1.0, "leader")
        self.assertEqual(bb2.role_for("d2"), "leader")
