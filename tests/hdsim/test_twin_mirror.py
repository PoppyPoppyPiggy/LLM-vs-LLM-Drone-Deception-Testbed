"""Swarm twin, unit 2: the mirror (what the swarm's own ground station received from each drone) and the
ground station controller that flies the formation. Offline: a scripted link stands in for SITL."""
import asyncio
import unittest

from hdsim.twin.gcs import SwarmGcs, formation_target
from hdsim.twin.mirror import Mirror
from hdsim.world import build_world
from hdsim.skills.catalog import load_attack_skills


class MirrorTest(unittest.TestCase):
    def setUp(self):
        self.m = Mirror()
        m = self.m
        m.ingest(2, "HEARTBEAT", {"type": 2, "autopilot": 3, "base_mode": 89, "custom_mode": 4, "system_status": 4}, 10.0)
        m.ingest(2, "GLOBAL_POSITION_INT", {"lat": 372419000, "lon": -1157969000, "alt": 187000,
                                            "relative_alt": 50000, "hdg": 9000, "time_boot_ms": 61000}, 10.2)
        for i, (k, v) in enumerate([("SYSID_THISMAV", 2.0), ("FRAME_CLASS", 1.0)]):
            m.ingest(2, "PARAM_VALUE", {"param_id": k, "param_value": v, "param_count": 2, "param_index": i}, 11.0)
        m.ingest(2, "AUTOPILOT_VERSION", {"flight_sw_version": 0x04040400, "board_version": 0}, 11.5)

    def test_state_holds_live_values_and_tables(self):
        s = self.m.state(2, t=11.6)
        self.assertEqual(s["position"]["lat"], 372419000)
        self.assertEqual(s["params"]["SYSID_THISMAV"], 2.0)
        self.assertEqual(s["param_count"], 2)
        self.assertTrue(s["params_complete"])
        self.assertEqual(s["heartbeat"]["custom_mode"], 4)
        self.assertEqual(s["autopilot_version"]["flight_sw_version"], 0x04040400)
        self.assertAlmostEqual(s["age_s"], 0.1, places=6)

    def test_state_at_a_past_time_uses_what_was_known_then(self):
        self.m.ingest(2, "GLOBAL_POSITION_INT", {"lat": 372420000, "lon": -1157969000, "alt": 187000,
                                                "relative_alt": 50000, "hdg": 9000, "time_boot_ms": 62000}, 11.2)
        self.assertEqual(self.m.state(2, t=10.5)["position"]["lat"], 372419000)
        self.assertEqual(self.m.state(2, t=11.3)["position"]["lat"], 372420000)

    def test_freshness(self):
        ok, stale = self.m.fresh([2], t=11.9, max_age_s=1.0)
        self.assertTrue(ok)
        ok, stale = self.m.fresh([2, 3], t=13.0, max_age_s=1.0)
        self.assertFalse(ok)
        self.assertEqual(sorted(stale), [2, 3])

    def test_firmware_response_times_are_measured(self):
        self.m.request(2, "PARAM_VALUE", 20.0)
        self.m.ingest(2, "PARAM_VALUE", {"param_id": "SYSID_THISMAV", "param_value": 2.0, "param_count": 2,
                                         "param_index": 0}, 20.004)
        self.assertEqual([round(x, 3) for x in self.m.response_times("PARAM_VALUE")], [0.004])

    def test_unknown_drone_has_no_state(self):
        with self.assertRaises(KeyError):
            self.m.state(9, t=1.0)


class _Link:
    """Scripted stand-in for a MAVLink connection: records what the GCS sends, plays what drones send."""
    def __init__(self, incoming):
        self.sent, self.incoming = [], list(incoming)

    def send(self, sysid, mtype, **fields):
        self.sent.append((sysid, mtype, fields))

    async def recv(self, timeout):
        if self.incoming:
            return self.incoming.pop(0)
        await asyncio.sleep(0)
        return None


def world():
    return build_world(6, 0.34, 1, load_attack_skills(), honey_roles=("follower",))


class GcsTest(unittest.TestCase):
    def test_bring_up_fetches_tables_and_arms_in_guided(self):
        hb = {"type": 2, "autopilot": 3, "base_mode": 89, "custom_mode": 4, "system_status": 3}
        link = _Link([(1, "HEARTBEAT", hb), (2, "HEARTBEAT", hb)])
        gcs = SwarmGcs(link, Mirror(), world(), sysids=[1, 2], clock=lambda: 5.0)
        ok = asyncio.run(gcs.bring_up(timeout_s=0.05))
        self.assertTrue(ok)
        kinds = [(s, m, f.get("command")) for s, m, f in link.sent]
        for sid in (1, 2):
            self.assertIn((sid, "PARAM_REQUEST_LIST", None), kinds)
            self.assertIn((sid, "COMMAND_LONG", "MAV_CMD_REQUEST_MESSAGE"), kinds)
            self.assertIn((sid, "MISSION_REQUEST_LIST", None), kinds)
            self.assertIn((sid, "SET_MODE", None), kinds)
            self.assertIn((sid, "COMMAND_LONG", "MAV_CMD_COMPONENT_ARM_DISARM"), kinds)

    def test_missing_drone_fails_bring_up(self):
        link = _Link([(1, "HEARTBEAT", {"type": 2, "autopilot": 3})])
        gcs = SwarmGcs(link, Mirror(), world(), sysids=[1, 2], clock=lambda: 5.0)
        self.assertFalse(asyncio.run(gcs.bring_up(timeout_s=0.05)))
        self.assertIn("2", gcs.problem)

    def test_formation_targets_follow_hdsim_slots(self):
        w = world()
        a = formation_target(w, slot=0, t=0.0)
        b = formation_target(w, slot=0, t=60.0)
        self.assertNotEqual((a["lat_int"], a["lon_int"]), (b["lat_int"], b["lon_int"]))
        self.assertEqual(a["alt"], 50.0)


if __name__ == "__main__":
    unittest.main()
