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

    def test_shift_moves_every_time_so_bring_up_ends_at_zero(self):
        m = Mirror()
        m.ingest(1, "HEARTBEAT", {"type": 2}, 30.0)
        m.ingest(1, "PARAM_VALUE", {"param_id": "A", "param_value": 1.0, "param_count": 1}, 10.0)
        m.request(1, "AUTOPILOT_VERSION", 29.0)
        m.shift(-30.0)
        self.assertEqual(m.last[1], 0.0)
        self.assertTrue(m.state(1, 0.0)["params_complete"])
        self.assertTrue(m.fresh([1], 0.5, 1.0)[0])
        m.ingest(1, "AUTOPILOT_VERSION", {"flight_sw_version": 1}, 0.5)
        self.assertEqual(m.response_times("AUTOPILOT_VERSION"), [1.5])

    def test_gaps_over_one_second_are_recorded_per_drone(self):
        m = Mirror()
        for t in (0.0, 0.5, 2.0, 2.5, 5.5):
            m.ingest(3, "HEARTBEAT", {"type": 2}, t)
        gaps = m.summary()["gaps"][3]
        self.assertEqual([(g["t"], g["s"]) for g in gaps], [(0.5, 1.5), (2.5, 3.0)])
        self.assertTrue(all(isinstance(g["wall"], float) for g in gaps))

    def test_gap_start_moves_with_the_episode_clock(self):
        """Each gap carries its start time so it can be matched against the radio's per-pair vectors."""
        m = Mirror()
        m.ingest(3, "HEARTBEAT", {"type": 2}, 10.0)
        m.ingest(3, "HEARTBEAT", {"type": 2}, 12.0)
        m.shift(-10.0)
        self.assertEqual(m.summary()["gaps"][3][0]["t"], 0.0)

    def test_response_time_is_from_the_send_that_was_answered(self):
        """A request resent because the firmware was still booting is timed from the resend, not the first send
        (smoke_twin8b: 2.3 s = the 2 s retry period, not the link); resends are counted apart."""
        m = Mirror()
        m.request(1, "AUTOPILOT_VERSION", 10.0)
        m.request(1, "AUTOPILOT_VERSION", 12.0, resend=True)
        m.ingest(1, "AUTOPILOT_VERSION", {"flight_sw_version": 1}, 12.25)
        self.assertEqual(m.response_times("AUTOPILOT_VERSION"), [0.25])
        self.assertEqual(m.summary()["resends"], {"AUTOPILOT_VERSION": 1})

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


class _Drones(_Link):
    """Answers like ArduCopter: mission protocol requests, arming refused until `ready_after` attempts."""
    def __init__(self, sysids, ready_after=2):
        super().__init__([(s, "HEARTBEAT", {"type": 2, "autopilot": 3, "base_mode": 89, "custom_mode": 0,
                                            "system_status": 3}) for s in sysids])
        self.ready_after, self.tries, self.armed = ready_after, {}, set()

    def send(self, sysid, mtype, **f):
        super().send(sysid, mtype, **f)
        if mtype == "MISSION_COUNT":
            self.incoming.append((sysid, "MISSION_REQUEST_INT", {"seq": 0}))
        elif mtype == "MISSION_ITEM_INT":
            nxt = f["seq"] + 1
            self.incoming.append((sysid, "MISSION_ACK", {"type": 0}) if nxt >= f["count"]
                                 else (sysid, "MISSION_REQUEST_INT", {"seq": nxt}))
        elif mtype == "COMMAND_LONG" and f.get("command") == "MAV_CMD_COMPONENT_ARM_DISARM":
            self.tries[sysid] = self.tries.get(sysid, 0) + 1
            if self.tries[sysid] > self.ready_after:
                self.armed.add(sysid)
            self.incoming.append((sysid, "HEARTBEAT", {"type": 2, "autopilot": 3, "custom_mode": 4,
                                                       "base_mode": 89 | (128 if sysid in self.armed else 0),
                                                       "system_status": 4 if sysid in self.armed else 3}))
        elif mtype == "PARAM_REQUEST_LIST":
            self.incoming.append((sysid, "PARAM_VALUE", {"param_id": "SYSID_THISMAV", "param_value": float(sysid),
                                                         "param_count": 1}))
        elif mtype == "REQUEST_DATA_STREAM" and f.get("stream") == "POSITION" and not getattr(self, "mute", set()) & {sysid}:
            for _ in range(3):
                self.incoming.append((sysid, "GLOBAL_POSITION_INT", {"relative_alt": 0, "lat": 0, "lon": 0}))
        elif mtype == "COMMAND_LONG" and f.get("command") == "MAV_CMD_NAV_TAKEOFF":
            self.incoming.append((sysid, "GLOBAL_POSITION_INT", {"relative_alt": 50000, "lat": 0, "lon": 0}))


class GcsTest(unittest.TestCase):
    def test_one_stray_position_is_not_a_configured_stream(self):
        """A firmware still booting can send each stream message once and fall silent: setup is done only when
        positions keep coming."""
        class OneShot(_Drones):
            def send(self, sysid, mtype, **f):
                if mtype == "REQUEST_DATA_STREAM" and f.get("stream") == "POSITION":
                    self.n = getattr(self, "n", 0) + 1
                    if self.n <= 2:                       # first requests: one position, then silence
                        _Link.send(self, sysid, mtype, **f)
                        self.incoming.append((sysid, "GLOBAL_POSITION_INT", {"relative_alt": 0}))
                        return
                super().send(sysid, mtype, **f)
        link = OneShot([1], ready_after=0)
        gcs = SwarmGcs(link, Mirror(), world(), sysids=[1], clock=lambda: 5.0, slots={1: 0}, horizon_s=600.0)
        gcs.ARM_RETRY_S = gcs.RETRY_S = 0.0
        self.assertTrue(asyncio.run(gcs.bring_up(timeout_s=3.0)), gcs.problem)
        self.assertGreater(sum(1 for s, m, f in link.sent if m == "REQUEST_DATA_STREAM" and f["stream"] == "POSITION"), 2)

    def test_keep_asks_again_when_a_drones_stream_stops(self):
        t = {"now": 10.0}
        link = _Link([(1, "HEARTBEAT", {"type": 2})])
        m = Mirror()
        m.ingest(1, "GLOBAL_POSITION_INT", {"lat": 0}, 5.0)          # last position 5 s ago
        gcs = SwarmGcs(link, m, world(), sysids=[1], clock=lambda: t["now"], slots={1: 0}, horizon_s=60.0)
        calls = {"n": 0}

        def until():
            calls["n"] += 1
            return calls["n"] > 2
        asyncio.run(gcs.keep(until, period_s=0.01))
        self.assertIn("REQUEST_DATA_STREAM", [mt for s, mt, f in link.sent])
        # every in-episode re-request is logged with its time, to check it against stalls seen on the radio side
        self.assertEqual(m.summary()["stream_rerequests"], {1: [10.0]})

    def test_bring_up_repeats_requests_a_booting_firmware_ignored(self):
        """The firmware restarts when the episode starts; what the GCS sends in its first seconds is dropped.
        A ground station repeats unanswered requests (stream rates, parameters, mission count) until answered."""
        class Booting(_Drones):
            def send(self, sysid, mtype, **f):
                self.seen = getattr(self, "seen", {})
                self.seen[sysid] = self.seen.get(sysid, 0) + 1
                if self.seen[sysid] <= 14:          # still initialising: recorded, not answered
                    _Link.send(self, sysid, mtype, **f)
                    return
                super().send(sysid, mtype, **f)
        link = Booting([1, 2], ready_after=0)
        gcs = SwarmGcs(link, Mirror(), world(), sysids=[1, 2], clock=lambda: 5.0, slots={1: 0, 2: 1},
                       horizon_s=600.0)
        gcs.ARM_RETRY_S = gcs.RETRY_S = 0.0
        self.assertTrue(asyncio.run(gcs.bring_up(timeout_s=3.0)), gcs.problem)
        self.assertEqual(gcs.mission_ok, {1, 2})

    def test_pump_returns_under_a_continuous_stream(self):
        """Nine drones at the requested rates never leave a 50 ms gap: pump must still hand control back."""
        class Flood:
            def send(self, *a, **k):
                pass

            async def recv(self, timeout):
                await asyncio.sleep(0.001)
                return 1, "HEARTBEAT", {"type": 2}
        gcs = SwarmGcs(Flood(), Mirror(), world(), sysids=[1], clock=lambda: 0.0, slots={1: 0}, horizon_s=60.0)

        async def go():
            return await asyncio.wait_for(gcs.pump(0.05), timeout=2.0)
        self.assertGreater(asyncio.run(go()), 0)

    def test_bring_up_requests_mission_planner_default_stream_rates(self):
        link = _Drones([1, 2])
        gcs = SwarmGcs(link, Mirror(), world(), sysids=[1, 2], clock=lambda: 5.0, slots={1: 0, 2: 1},
                       horizon_s=600.0)
        gcs.ARM_RETRY_S = 0.0
        self.assertTrue(asyncio.run(gcs.bring_up(timeout_s=2.0)), gcs.problem)
        for sid in (1, 2):
            got = {f["stream"]: f["rate_hz"] for s, m, f in link.sent if s == sid and m == "REQUEST_DATA_STREAM"}
            self.assertEqual(got, {"EXTENDED_STATUS": 2, "POSITION": 2, "EXTRA1": 4, "EXTRA2": 4, "EXTRA3": 2,
                                   "RAW_SENSORS": 2, "RC_CHANNELS": 2})
            first = next(i for i, (s, m, f) in enumerate(link.sent) if s == sid and m == "REQUEST_DATA_STREAM")
            mission = next(i for i, (s, m, f) in enumerate(link.sent) if s == sid and m == "MISSION_COUNT")
            self.assertLess(first, mission)

    def test_bring_up_tables_mission_arm_takeoff_auto(self):
        link = _Drones([1, 2])
        gcs = SwarmGcs(link, Mirror(), world(), sysids=[1, 2], clock=lambda: 5.0, slots={1: 0, 2: 1},
                       horizon_s=600.0)
        gcs.ARM_RETRY_S = 0.0
        ok = asyncio.run(gcs.bring_up(timeout_s=2.0))
        self.assertTrue(ok, gcs.problem)
        kinds = [(s, m, f.get("command")) for s, m, f in link.sent]
        for sid in (1, 2):
            self.assertIn((sid, "PARAM_REQUEST_LIST", None), kinds)
            self.assertIn((sid, "COMMAND_LONG", "MAV_CMD_REQUEST_MESSAGE"), kinds)
            self.assertIn((sid, "COMMAND_LONG", "MAV_CMD_NAV_TAKEOFF"), kinds)
            self.assertIn(sid, link.armed)
            self.assertIn(sid, gcs.mission_ok)
            modes = [f["custom_mode"] for s, m, f in link.sent if s == sid and m == "SET_MODE"]
            self.assertEqual(modes[-1], 3)                    # AUTO: flies its own mission, as the emulator says
            items = [f for s, m, f in link.sent if s == sid and m == "MISSION_ITEM_INT"]
            self.assertEqual([i["seq"] for i in items], list(range(items[0]["count"])))
            self.assertEqual(items[1]["command"], "MAV_CMD_NAV_TAKEOFF")
            self.assertTrue(all(i["command"] == "MAV_CMD_NAV_WAYPOINT" for i in items[2:]))
        self.assertTrue(any(m == "PARAM_SET" and f["param_id"] == "WPNAV_SPEED" for s, m, f in link.sent))

    def test_arming_retried_until_the_firmware_is_ready(self):
        link = _Drones([1], ready_after=3)
        gcs = SwarmGcs(link, Mirror(), world(), sysids=[1], clock=lambda: 5.0, slots={1: 0}, horizon_s=300.0)
        gcs.ARM_RETRY_S = 0.0
        self.assertTrue(asyncio.run(gcs.bring_up(timeout_s=2.0)), gcs.problem)
        self.assertEqual(link.tries[1], 4)

    def test_two_bodies_on_one_slot_fly_five_metres_apart(self):
        gcs = SwarmGcs(_Link([]), Mirror(), world(), sysids=[1, 101], clock=lambda: 0.0, slots={1: 0, 101: 0})
        a, b = gcs.mission(1), gcs.mission(101)
        self.assertEqual(b[2]["z"] - a[2]["z"], 5.0)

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


class PymavlinkBatchTest(unittest.TestCase):
    def test_recv_drains_waiting_messages_in_one_trip_to_the_reader_thread(self):
        """At ~600 msg/s one executor round trip per message congests the episode loop: read in batches."""
        from hdsim.twin.gcs import PymavlinkLink

        class Msg:
            def __init__(self, i):
                self.i = i

            def get_type(self):
                return "HEARTBEAT"

            def get_srcSystem(self):
                return 1

            def to_dict(self):
                return {"i": self.i}

        class Conn:
            def __init__(self, n):
                self.left, self.calls_blocking = list(range(n)), 0

            def recv_match(self, blocking=False, timeout=None):
                if blocking:
                    self.calls_blocking += 1
                return Msg(self.left.pop(0)) if self.left else None

        link = object.__new__(PymavlinkLink)
        link.m = Conn(300)
        trips = []
        loop = asyncio.new_event_loop()
        orig = loop.run_in_executor

        def counting(ex, fn, *a):
            trips.append(1)
            return orig(ex, fn, *a)
        loop.run_in_executor = counting

        async def go():
            got = []
            while True:
                m = await link.recv(0.01)
                if m is None:
                    return got
                got.append(m[2]["i"])
        try:
            got = loop.run_until_complete(go())
        finally:
            loop.close()
        self.assertEqual(got, list(range(300)))          # order kept, nothing lost
        self.assertLessEqual(len(trips), 5)
