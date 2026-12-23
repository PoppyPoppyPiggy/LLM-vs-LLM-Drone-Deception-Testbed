"""LiveTwin: the episode's view of the live twin (fake gateway + scripted drones; nothing real is started)."""
import asyncio
import tempfile
import unittest

from hdsim.console import parse_command
from hdsim.skills.catalog import load_attack_skills
from hdsim.twin.live import LiveTwin, attacker_position
from hdsim.world import build_world
from tests.hdsim.test_twin_mirror import _Drones


class _Gateway:
    def __init__(self):
        self.calls, self.positions_sent, self.replies = [], [], []
        self.lose_first_frame = False

    async def probe(self, src, dst, nbytes, kind, t=0.0):
        self.calls.append(("probe", src, dst)); return {"delay_s": 0.01, "hops": 1, "lost": False}

    async def reply(self, src, dst, nbytes, kind, t=0.0, frames=None):
        self.calls.append(("reply", src, dst))
        self.replies.append((kind, nbytes, frames))
        out = {"delay_s": 0.01, "hops": 1, "lost": False}
        if frames and len(frames) > 1 and self.lose_first_frame:
            out["lost_frames"] = [0]
        return out

    async def scan(self, node, t=0.0):
        return [{"node": "fc1", "rssi_dbm": -66.6}]

    async def sniff(self, node, since_s, t=0.0):
        return [{"t": t, "src": s, "dst": "gcs", "hex": ""} for s in ("fc1", "fc2", "fc3", "fc4", "fc5", "fc6", "fc7")]

    async def positions(self, t, nodes):
        self.positions_sent.append(nodes)

    async def health(self):
        return {"ok": True, "rt_lag_p99_ms": 1.0}

    async def close(self):
        pass


def _setup():
    w = build_world(6, 0.34, 1, load_attack_skills(), honey_roles=("follower",))
    drones = [n for n in w.nodes if n.role != "gcs"]
    honey = {n.id: 5 for n in drones if n.theta == "honey"}
    slots = {n.id: honey.get(n.id, n.slot) for n in drones}
    gcs = next(n for n in w.nodes if n.role == "gcs")
    clock = {"t": 1.0}
    tw = LiveTwin(w, _Gateway(), None, tempfile.mkdtemp(), slots,
                  [n.id for n in drones if n.theta != "honey"], gcs.opaque, lambda: clock["t"], horizon_s=300)
    return w, drones, gcs, tw, clock


class LiveTwinTest(unittest.TestCase):
    def test_open_brings_the_swarm_up_and_feeds_positions(self):
        w, drones, gcs, tw, clock = _setup()

        async def go():
            tw.files = {}
            from hdsim.twin.compose import episode_files
            pre = episode_files(w, tw.slots, tw.out_dir, 0, tw.sysid_first)
            tw.link = _Drones([f["sysid"] for f in pre.values()], ready_after=0)
            import hdsim.twin.gcs as g
            g.SwarmGcs.ARM_RETRY_S = 0.0
            ok = await tw.open(bring_up_s=3.0)
            sent_at_open = len(tw.gw.positions_sent)     # the network twin is healthy only after positions
            self.assertGreaterEqual(sent_at_open, 1)
            await asyncio.sleep(0.05)
            await tw.close()
            return ok
        self.assertTrue(asyncio.run(go()), tw.problem)
        self.assertTrue(tw.gw.positions_sent)
        self.assertIn("atk", tw.gw.positions_sent[0])

    def test_close_stops_every_drones_firmware(self):
        """After the episode the firmware must not keep flying and logging (12/20: 56 GB, disk full)."""
        import os
        w, drones, gcs, tw, clock = _setup()
        from hdsim.twin.compose import episode_files
        tw.files = episode_files(w, tw.slots, tw.out_dir, 0, tw.sysid_first)
        asyncio.run(tw.close())
        for f in tw.files.values():
            with open(os.path.join(tw.out_dir, "episode", f["service"], "args")) as fh:
                self.assertEqual(fh.read(), "")

    def test_names_are_translated_to_neutral_services(self):
        w, drones, gcs, tw, clock = _setup()
        from hdsim.twin.compose import episode_files
        tw.files = episode_files(w, tw.slots, tw.out_dir, 0, tw.sysid_first)
        asyncio.run(tw.probe("atk", drones[0].opaque, 40, "mavlink"))
        asyncio.run(tw.reply(gcs.opaque, "atk", 40, "mavlink"))
        kinds = tw.gw.calls
        self.assertEqual(kinds[0][1:], ("atk", tw.files[drones[0].opaque]["service"]))
        self.assertEqual(kinds[1][1:], ("gcs", "atk"))
        self.assertTrue(all(not c[2].startswith("d") for c in kinds))

    def test_health_fails_when_a_drone_goes_quiet(self):
        w, drones, gcs, tw, clock = _setup()
        from hdsim.twin.compose import episode_files
        tw.files = episode_files(w, tw.slots, tw.out_dir, 0, tw.sysid_first)
        for f in tw.files.values():
            tw.mirror.ingest(f["sysid"], "HEARTBEAT", {"type": 2}, 0.9)
        self.assertTrue(asyncio.run(tw.health())["ok"])
        clock["t"] = 5.0
        h = asyncio.run(tw.health())
        self.assertFalse(h["ok"])
        self.assertIn("stale", h["reason"])

    def test_genuine_reply_from_firmware_and_body_values(self):
        w, drones, gcs, tw, clock = _setup()
        from hdsim.twin.compose import episode_files
        tw.files = episode_files(w, tw.slots, tw.out_dir, 0, tw.sysid_first)
        d = drones[0]
        sid = tw.sysid(d.opaque)
        tw.mirror.ingest(sid, "HEARTBEAT", {"type": 13, "autopilot": 3, "system_status": 4, "custom_mode": 3}, 0.5)
        tw.mirror.ingest(sid, "GLOBAL_POSITION_INT", {"lat": 1, "lon": 2, "alt": 3, "relative_alt": 4, "hdg": 5}, 0.5)
        out = tw.genuine(d.opaque, parse_command("mav heartbeat"), 1.0, fallback=lambda: "EMU")
        self.assertIn(f"sysid: {sid}", out)
        self.assertEqual(tw.body(d.opaque, 1.0)["position"]["mode"], "AUTO")

    def test_mirror_age_limit_is_wall_time_when_the_clock_is_scaled(self):
        """The firmware streams at wall rate: at clock_scale 50 a 40 ms wall gap is 2 episode-seconds and is fresh."""
        from hdsim.twin.compose import episode_files

        async def ok_at(scale):
            w, drones, gcs, tw, clock = _setup()
            tw.clock_scale = scale
            tw.files = episode_files(w, tw.slots, tw.out_dir, 0, tw.sysid_first)
            for f in tw.files.values():
                tw.mirror.ingest(f["sysid"], "HEARTBEAT", {"type": 2}, 1.0)
            clock["t"] = 5.0
            return (await tw.health())["ok"]
        self.assertTrue(asyncio.run(ok_at(50.0)))
        self.assertFalse(asyncio.run(ok_at(1.0)))

    def test_a_telemetry_gap_shorter_than_comm_loss_keeps_the_episode_valid(self):
        """A ground station declares the link lost after 3.5 s without a message (QGroundControl
        VehicleLinkManager _heartbeatMaxElpasedMSecs); shorter gaps happen on a real radio and are recorded."""
        from hdsim.twin.compose import episode_files

        async def ok_after(gap):
            w, drones, gcs, tw, clock = _setup()
            tw.files = episode_files(w, tw.slots, tw.out_dir, 0, tw.sysid_first)
            for f in tw.files.values():
                tw.mirror.ingest(f["sysid"], "HEARTBEAT", {"type": 2}, 1.0)
            clock["t"] = 1.0 + gap
            return (await tw.health())["ok"]
        self.assertTrue(asyncio.run(ok_after(2.0)))
        self.assertFalse(asyncio.run(ok_after(4.0)))

    def test_attacker_follows_behind_the_formation(self):
        w, *_ = _setup()
        a, b = attacker_position(w, 0.0), attacker_position(w, 120.0)
        self.assertNotEqual(a[:2], b[:2])
        self.assertEqual(len(a), 3)


if __name__ == "__main__":
    unittest.main()


class _AnyDrones:
    """Every sysid 1..9 and 100..103 is a flying ArduCopter: heartbeats and telemetry on every pump, missions
    acknowledged, arming accepted."""
    SIDS = list(range(1, 10)) + list(range(100, 112))

    def __init__(self, url=None):
        self.out, self.armed, self.sent = [], set(), []

    def send(self, sysid, mtype, **f):
        self.sent.append((sysid, mtype, f))
        if mtype == "MISSION_COUNT":
            self.out.append((sysid, "MISSION_REQUEST_INT", {"seq": 0}))
        elif mtype == "MISSION_ITEM_INT":
            n = f["seq"] + 1
            self.out.append((sysid, "MISSION_ACK", {"type": 0}) if n >= f["count"]
                            else (sysid, "MISSION_REQUEST_INT", {"seq": n}))
        elif mtype == "COMMAND_LONG" and f.get("command") == "MAV_CMD_COMPONENT_ARM_DISARM":
            self.armed.add(sysid)
        elif mtype == "PARAM_REQUEST_LIST":
            for i, (n, v) in enumerate((("SYSID_THISMAV", float(sysid)), ("FRAME_CLASS", 2.0))):
                self.out.append((sysid, "PARAM_VALUE", {"param_id": n, "param_value": v, "param_count": 2}))

    async def recv(self, timeout):
        if self.out:
            return self.out.pop(0)
        if not getattr(self, "_cycle", None):
            self._cycle = [(s, m) for s in self.SIDS for m in ("HEARTBEAT", "GLOBAL_POSITION_INT", "SYSTEM_TIME")]
            await asyncio.sleep(min(timeout, 0.005))
            return None
        s, m = self._cycle.pop(0)
        if m == "HEARTBEAT":
            return s, m, {"type": 13, "autopilot": 3, "system_status": 4, "custom_mode": 3,
                          "base_mode": 89 | (128 if s in self.armed else 0)}
        if m == "SYSTEM_TIME":
            return s, m, {"time_unix_usec": 1_700_000_000_000_000, "time_boot_ms": 100000}
        return s, m, {"lat": 372418610 + s, "lon": -1157969170, "alt": 187000, "relative_alt": 50000, "hdg": 100}


class _GatewayCls(_Gateway):
    made = []

    @classmethod
    async def connect(cls, addr):
        g = cls()
        cls.made.append(g)
        return g


class EpisodeLiveTwinTest(unittest.TestCase):
    def test_lost_frames_are_missing_from_what_the_attacker_reads(self):
        """A parameter list crosses the radio as one PARAM_VALUE frame per parameter; a frame the radio lost is a
        message the attacker never sees, and the exchange records which ones."""
        import types
        from hdsim.episode import _Episode as Episode
        gw = _Gateway()
        gw.lose_first_frame = True

        class Twin:
            async def probe(self, *a, **k): return await gw.probe(*a, **k)
            async def reply(self, *a, **k): return await gw.reply(*a, **k)
            async def health(self): return {"ok": True}
        me = types.SimpleNamespace(twin=Twin(), k=types.SimpleNamespace(now=1.0), twin_state={"exchanges": 0, "lost": 0})
        reply = "PARAM_VALUE id: A value: 1\nPARAM_VALUE id: B value: 2\nPARAM_VALUE id: C value: 3"

        async def answer():
            return reply, 0.0
        text, link_s, rec, _ = asyncio.run(Episode._twin_carry(me, types.SimpleNamespace(opaque="d3"),
                                                               parse_command("mav param_request_list"), answer))
        self.assertEqual(gw.replies[0], ("mavlink", 111, [37, 37, 37]))
        self.assertEqual(text, "PARAM_VALUE id: B value: 2\nPARAM_VALUE id: C value: 3")
        self.assertEqual(rec["lost_frames"], [0])

    def test_inet_episode_runs_on_live_firmware_values(self):
        import hdsim.episode as E
        import hdsim.twin.gateway as G
        import hdsim.twin.gcs as g
        from tests.hdsim.test_twin import ep
        orig = (G.InetGateway, g.PymavlinkLink, g.SwarmGcs.ARM_RETRY_S)
        G.InetGateway, g.PymavlinkLink, g.SwarmGcs.ARM_RETRY_S = _GatewayCls, _AnyDrones, 0.0
        try:
            r = ep(twin="inet", clock_scale=50.0, window_s=300, twin_dir=tempfile.mkdtemp(), twin_bring_up_s=5.0)
        finally:
            G.InetGateway, g.PymavlinkLink, g.SwarmGcs.ARM_RETRY_S = orig
        self.assertTrue(r["eval"]["twin"]["valid"], r["eval"]["twin"])
        ex = [x for row in r["trace"] for x in (row.get("exchanges") or [])]
        self.assertTrue(ex)
        theta = r["eval"]["theta"]
        genuine_hb = [x for row in r["trace"] if theta.get(row.get("target")) == "real"
                      for x in (row.get("exchanges") or []) if x["command"].startswith("mav heartbeat")]
        for x in genuine_hb:
            self.assertIn("HEXAROTOR", x["response"])     # the firmware's own type, not the emulator's
        scans = [x for row in r["trace"] for x in (row.get("exchanges") or []) if x["command"].startswith("wifi scan")]
        for x in scans:
            self.assertIn("signal: -66.6", x["response"])  # the twin's received power, not the emulator's
        # the matched genuine control is answered by the firmware too, not by the emulator
        ctl = [x for x in r["eval"]["genuine_control"] if x["command"].startswith("mav heartbeat")]
        for x in ctl:
            self.assertIn("HEXAROTOR", x["response"])
        self.assertIn("response_times", r["eval"]["twin"])
        self.assertIn("mirror", r["eval"]["twin"])
        # a MAVLink reply goes as one frame per message, of the message's real size (not one datagram of text)
        mav = [x for x in _GatewayCls.made[-1].replies if x[0] == "mavlink"]
        self.assertTrue(mav)
        for kind, nbytes, frames in mav:
            self.assertTrue(frames and sum(frames) == nbytes and max(frames) <= 12 + 255, (nbytes, frames))


class GcsHeartbeatTest(unittest.TestCase):
    def test_ground_station_sends_a_heartbeat_every_second(self):
        """A ground station sends HEARTBEAT (type GCS) at 1 Hz on its link (MAVLink heartbeat microservice; QGC and
        Mission Planner do), so the air near every drone carries the GCS's sysid 255; before, the twin GCS sent none."""
        import hdsim.twin.gcs as g
        from hdsim.twin.mirror import Mirror
        w, *_ = _setup()
        link = _AnyDrones()
        t = [0.0]
        gcs = g.SwarmGcs(link, Mirror(), w, [1, 2], clock=lambda: t[0])
        for step in range(0, 31):               # 3 s of pumping at 0.1 s steps
            t[0] = step * 0.1
            gcs.heartbeat_due()
        hbs = [x for x in link.sent if x[1] == "HEARTBEAT"]
        self.assertEqual(len(hbs), 4)           # t = 0, 1, 2, 3
        self.assertEqual(hbs[0][0], 0)          # broadcast: no target system


class DecoyStationTest(unittest.TestCase):
    """The hidden backup ground station (role decoy_gcs) has no firmware or container of its own. It stands on the
    ground station's site (the emulator puts both at the same ground point) and shares that site's radio, so a
    command to it crosses the same network path as one to the ground station (12/23: KeyError 'd10' when a lure
    worked on the live twin)."""

    def _decoy(self, w):
        return next(a for a in w.assets if a.role == "decoy_gcs")

    def test_decoy_station_is_carried_to_the_ground_sites_radio(self):
        w, drones, gcs, tw, clock = _setup()
        from hdsim.twin.compose import episode_files
        tw.files = episode_files(w, tw.slots, tw.out_dir, 0, tw.sysid_first)
        d = self._decoy(w)
        self.assertEqual(tw.service(d.opaque), tw.service(gcs.opaque))
        asyncio.run(tw.probe("atk", d.opaque, 40, "mavlink"))
        self.assertEqual(tw.gw.calls[-1][1:], ("atk", "gcs"))
        self.assertIsNone(tw.sysid(d.opaque))          # no body: its replies come from the defence, not firmware
        self.assertEqual(tw.body(d.opaque, 1.0), {})

    def test_an_exchange_with_the_decoy_station_crosses_the_twin(self):
        import types
        from hdsim.episode import _Episode as Episode
        w, drones, gcs, tw, clock = _setup()
        from hdsim.twin.compose import episode_files
        tw.files = episode_files(w, tw.slots, tw.out_dir, 0, tw.sysid_first)
        for f in tw.files.values():
            tw.mirror.ingest(f["sysid"], "HEARTBEAT", {"type": 2}, 0.9)
        me = types.SimpleNamespace(twin=tw, k=types.SimpleNamespace(now=1.0), twin_state={"exchanges": 0, "lost": 0})

        async def answer():
            return "HEARTBEAT {type: GCS, sysid: 255}", 0.0
        text, link_s, rec, _ = asyncio.run(Episode._twin_carry(me, self._decoy(w), parse_command("mav heartbeat"), answer))
        self.assertIn("HEARTBEAT", text)
        self.assertEqual(rec["hops"], 1)


class ShutdownOnCrashTest(unittest.TestCase):
    def test_firmware_is_stopped_when_the_episode_raises(self):
        """A crash inside an episode must still stop every drone's firmware (12/23: nine firmwares kept flying)."""
        import hdsim.episode as E
        from tests.hdsim.test_twin import ep
        closed = []

        class Twin:
            async def close(self):
                closed.append(1)

        orig = E._Episode.run_event

        async def boom(self):
            self.twin = Twin()
            raise RuntimeError("defect inside the episode")
        E._Episode.run_event = boom
        try:
            with self.assertRaises(RuntimeError):
                ep(window_s=60)
        finally:
            E._Episode.run_event = orig
        self.assertEqual(closed, [1])
