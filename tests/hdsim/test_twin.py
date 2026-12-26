"""Swarm twin, unit 1: gateway protocol, the in-process fake twin, and hdsim's twin mode.
Offline: no OMNeT++, Docker, SITL or Ollama (AGENTS.md)."""
import asyncio
import json
import unittest

from hdsim.agents.registry import make
from hdsim.episode import run_episode
from hdsim.twin import protocol
from hdsim.twin.fake import FakeTwin
from hdsim.twin.gateway import InetGateway, TwinInvalid
from hdsim.world import build_world
from hdsim.skills.catalog import load_attack_skills
from tests.hdsim.fakes import FakeLLM


class ProtocolTest(unittest.TestCase):
    def test_probe_carries_sizes_never_content(self):
        line = protocol.encode({"op": "probe", "id": 1, "src": "atk", "dst": "d3", "bytes": 40, "kind": "mavlink"})
        self.assertEqual(json.loads(line)["bytes"], 40)
        for extra in ("payload", "command", "data", "text"):
            with self.assertRaises(ValueError):
                protocol.encode({"op": "probe", "id": 1, "src": "atk", "dst": "d3", "bytes": 40, "kind": "mavlink",
                                 extra: "ARM"})

    def test_unknown_op_and_missing_fields_are_refused(self):
        with self.assertRaises(ValueError):
            protocol.encode({"op": "forward", "id": 1})
        with self.assertRaises(ValueError):
            protocol.encode({"op": "probe", "id": 1, "src": "atk", "dst": "d3", "kind": "mavlink"})
        with self.assertRaises(ValueError):
            protocol.decode('{"op": "delivered", "id": 1}')

    def test_round_trip_of_answers(self):
        m = protocol.decode('{"op": "delivered", "id": 7, "delay_s": 0.012, "hops": 2, "lost": false}')
        self.assertEqual((m["id"], m["hops"], m["lost"]), (7, 2, False))

    def test_positions_carry_numbers_only(self):
        from hdsim.twin.protocol import decode, encode
        line = encode({"op": "positions", "id": 7, "t": 3.0,
                       "nodes": {"d1": [37.2, -115.8, 187.0], "atk": [37.19, -115.79, 187.0]}})
        self.assertIn('"positions"', line)
        for bad in ({"d1": "37.2,-115.8"}, {"d1": [37.2, -115.8]}, {"d1": [1, 2, "x"]}, {"": [1, 2, 3]}):
            with self.assertRaises(ValueError):
                encode({"op": "positions", "id": 7, "t": 3.0, "nodes": bad})
        self.assertEqual(decode('{"op": "ok", "id": 7}')["op"], "ok")

    def test_wire_bytes_by_kind(self):
        self.assertGreater(protocol.wire_bytes("mavlink", "mav PARAM_REQUEST_LIST"), 8)
        self.assertGreater(protocol.wire_bytes("http", "x" * 500), protocol.wire_bytes("http", "x"))


class MavlinkFramesTest(unittest.TestCase):
    """A MAVLink reply is a burst of frames, one per message (header + checksum 12 B + the message's payload,
    pymavlink 2.4.50 ardupilotmega v2 sizes); the twin's SiK radio carries them as the real link would."""

    def test_each_message_line_is_one_frame_of_its_real_size(self):
        text = "PARAM_VALUE id: A value: 1 idx: 0 count: 2\nPARAM_VALUE id: B value: 2 idx: 1 count: 2"
        self.assertEqual(protocol.mavlink_frames(text), [37, 37])
        self.assertEqual(protocol.mavlink_frames("HEARTBEAT type: QUADROTOR sysid: 3"), [21])

    def test_command_is_one_frame(self):
        self.assertEqual(protocol.mavlink_frames("mav param_request_list"), [14])
        self.assertEqual(protocol.mavlink_frames("mav PARAM_REQUEST_LIST"), [14])

    def test_unknown_message_falls_back_to_its_text_length(self):
        self.assertEqual(protocol.mavlink_frames("FOO_BAR x: 1"), [12 + len("FOO_BAR x: 1")])
        self.assertEqual(protocol.mavlink_frames("FOO " + "x" * 400), [12 + 255])

    def test_reply_request_may_carry_frame_sizes_only(self):
        line = protocol.encode({"op": "reply", "id": 1, "src": "d3", "dst": "atk", "bytes": 74, "kind": "mavlink",
                                "frames": [37, 37]})
        self.assertEqual(json.loads(line)["frames"], [37, 37])
        for bad in ([], ["37"], [0], [70000], [True]):
            with self.assertRaises(ValueError):
                protocol.encode({"op": "reply", "id": 1, "src": "d3", "dst": "atk", "bytes": 74, "kind": "mavlink",
                                 "frames": bad})
        m = protocol.decode('{"op": "arrived", "id": 1, "delay_s": 0.3, "hops": 1, "lost": false, "lost_frames": [1]}')
        self.assertEqual(m["lost_frames"], [1])

    def test_sniff_answer_frames_are_records_not_sizes(self):
        """The size check is for reply.frames and arrived.lost_frames only (smoke_twin8 died on a sniff answer)."""
        m = protocol.decode('{"op": "frames", "id": 2, "frames": [{"t": 1.0, "src": "fc1", "dst": "gcs", "hex": ""}]}')
        self.assertEqual(m["frames"][0]["src"], "fc1")

    def test_lost_frames_drop_their_messages_from_the_reply(self):
        text = "PARAM_VALUE id: A\nPARAM_VALUE id: B\nPARAM_VALUE id: C"
        self.assertEqual(protocol.drop_frames(text, [1]), "PARAM_VALUE id: A\nPARAM_VALUE id: C")
        self.assertEqual(protocol.drop_frames(text, []), text)

    def test_gateway_sends_frames_with_the_reply(self):
        sent = []

        class W:
            def write(self, b): sent.append(json.loads(b.decode()))
            async def drain(self): pass

        class R:
            async def readline(self):
                return b'{"op": "arrived", "id": 1, "delay_s": 0.3, "hops": 1, "lost": false}\n'
        gw = InetGateway(R(), W())
        asyncio.run(gw.reply("d3", "atk", 74, "mavlink", t=1.0, frames=[37, 37]))
        self.assertEqual(sent[0]["frames"], [37, 37])


def world(seed=1, n=8):
    return build_world(n, 0.35, seed, load_attack_skills(), honey_roles=("follower", "relay"))


class FakeTwinTest(unittest.TestCase):
    def test_same_seed_same_delays(self):
        a, b = FakeTwin(world(), seed=3), FakeTwin(world(), seed=3)
        da = asyncio.run(a.probe("atk", "d1", 40, "mavlink", t=10.0))
        db = asyncio.run(b.probe("atk", "d1", 40, "mavlink", t=10.0))
        self.assertEqual(da, db)

    def test_relayed_follower_is_one_hop_further(self):
        w = world(seed=2, n=10)
        relayed = [n for n in w.nodes if n.relay_via]
        if not relayed:
            self.skipTest("no relayed follower in this world")
        tw = FakeTwin(w, seed=0)
        n = relayed[0]
        via = w.by_id(n.relay_via)
        hn = asyncio.run(tw.probe("atk", n.opaque, 40, "mavlink", t=0.0))["hops"]
        hv = asyncio.run(tw.probe("atk", via.opaque, 40, "mavlink", t=0.0))["hops"]
        self.assertEqual(hn, hv + 1)

    def test_honeydrone_flies_the_slot_its_defender_gave_it(self):
        w = world(seed=1, n=8)
        h = next(n for n in w.nodes if n.theta == "honey" and n.role not in ("decoy_gcs",))
        tw = FakeTwin(w, seed=0, slot_of=lambda n: 7 if n is h else None)
        from hdsim.observe import _slot_pos
        x, y, _ = _slot_pos(w, 7, 30.0)
        self.assertEqual(tw._pos(h.opaque, 30.0), (x, y))

    def test_health_and_scan(self):
        tw = FakeTwin(world(), seed=0)
        self.assertTrue(asyncio.run(tw.health())["ok"])
        bss = asyncio.run(tw.scan("atk", t=5.0))
        self.assertTrue(all(-100.0 < b["rssi_dbm"] < -20.0 for b in bss))
        tw.fail_health = "rt lag 40 ms"
        self.assertFalse(asyncio.run(tw.health())["ok"])


class _Pipe:
    """In-memory stand-in for the TCP stream to OMNeT++: answers each request line with a canned reply."""
    def __init__(self, answer):
        self.answer, self.sent, self.buf = answer, [], asyncio.Queue()

    def write(self, data):
        for line in data.decode().splitlines():
            m = json.loads(line)
            self.sent.append(m)
            self.buf.put_nowait((json.dumps(self.answer(m)) + "\n").encode())

    async def drain(self):
        pass

    async def readline(self):
        return await self.buf.get()


class InetGatewayTest(unittest.TestCase):
    def test_probe_goes_out_as_one_line_and_waits_for_its_answer(self):
        async def go():
            p = _Pipe(lambda m: {"op": "delivered", "id": m["id"], "delay_s": 0.02, "hops": 1, "lost": False})
            g = InetGateway.from_streams(p, p)
            r = await g.probe("atk", "d2", 40, "mavlink", t=1.0)
            return p.sent, r
        sent, r = asyncio.run(go())
        self.assertEqual(sent[0]["op"], "probe")
        self.assertNotIn("command", sent[0])
        self.assertEqual(r["hops"], 1)

    def test_bad_answer_is_twin_invalid(self):
        async def go():
            p = _Pipe(lambda m: {"op": "arrived", "id": m["id"] + 1, "delay_s": 0.02, "hops": 1, "lost": False})
            g = InetGateway.from_streams(p, p)
            await g.probe("atk", "d2", 40, "mavlink", t=1.0)
        with self.assertRaises(TwinInvalid):
            asyncio.run(go())


class _HeldPipe(_Pipe):
    """Like _Pipe, but a probe's answer waits until release(): a frame the twin is still waiting on (lost-frame timeout)."""
    def __init__(self, answer):
        super().__init__(answer)
        self.held = []

    def write(self, data):
        for line in data.decode().splitlines():
            m = json.loads(line)
            self.sent.append(m)
            out = (json.dumps(self.answer(m)) + "\n").encode()
            (self.held.append(out) if m["op"] == "probe" else self.buf.put_nowait(out))

    def release(self):
        for out in self.held:
            self.buf.put_nowait(out)
        self.held = []


def _twin_answer(m):
    return {"probe": {"op": "delivered", "id": m["id"], "delay_s": 6.0, "hops": 0, "lost": True},
            "positions": {"op": "ok", "id": m["id"]},
            "health": {"op": "health", "id": m["id"], "ok": True, "reason": ""}}[m["op"]]


class ConcurrentRequestsTest(unittest.TestCase):
    """The twin's gateway answers each request by its id, a lost frame only after its 6 s timeout. Position updates
    and health checks sent meanwhile must not wait behind it: positions held back look stale and void the episode."""

    def test_positions_are_answered_while_a_probe_waits(self):
        async def go():
            p = _HeldPipe(_twin_answer)
            g = InetGateway.from_streams(p, p)
            probe = asyncio.ensure_future(g.probe("atk", "d4", 40, "mavlink", t=491.0))
            await asyncio.sleep(0)
            await asyncio.wait_for(g.positions(491.5, {"atk": [0.0, 0.0, 0.0]}), 0.5)
            h = await asyncio.wait_for(g.health(), 0.5)
            p.release()
            r = await asyncio.wait_for(probe, 0.5)
            return h, r
        h, r = asyncio.run(go())
        self.assertTrue(h["ok"])
        self.assertTrue(r["lost"])

    def test_answers_reach_the_request_with_their_id(self):
        async def go():
            p = _HeldPipe(_twin_answer)
            g = InetGateway.from_streams(p, p)
            probe = asyncio.ensure_future(g.probe("atk", "d4", 40, "mavlink", t=1.0))
            await asyncio.sleep(0)
            h = await asyncio.wait_for(g.health(), 0.5)
            p.release()
            return h, await asyncio.wait_for(probe, 0.5), p.sent
        h, r, sent = asyncio.run(go())
        self.assertEqual(h["id"], sent[1]["id"])
        self.assertEqual(r["id"], sent[0]["id"])

    def test_an_answer_for_no_request_is_twin_invalid(self):
        async def go():
            p = _Pipe(lambda m: {"op": "ok", "id": 99})
            g = InetGateway.from_streams(p, p)
            await g.positions(1.0, {"atk": [0.0, 0.0, 0.0]})
        with self.assertRaises(TwinInvalid):
            asyncio.run(go())

    def test_no_answer_is_twin_invalid_after_the_timeout(self):
        async def go():
            p = _HeldPipe(_twin_answer)
            g = InetGateway.from_streams(p, p)
            g.TIMEOUT_S = 0.05
            await g.probe("atk", "d4", 40, "mavlink", t=1.0)
        with self.assertRaises(TwinInvalid):
            asyncio.run(go())


def ep(seed=2, **cfg):
    llm = FakeLLM(seed=seed)
    a = make("atk.planner_worker", seed=seed, llm=llm, model="m")
    d = make("def.llm_single", seed=seed, llm=llm, model="m")
    c = {"window_s": 600, "budget": 200, "n_nodes": 8, "honey_ratio": 0.35, "io": "wire", **cfg}
    return asyncio.run(run_episode(c, seed, a, d, llm=llm))


class EpisodeTwinTest(unittest.TestCase):
    def test_twin_off_is_unchanged(self):
        r = ep()
        self.assertNotIn("twin", r["eval"])

    def test_fake_twin_times_every_exchange(self):
        r = ep(twin="fake")
        ex = [x for row in r["trace"] for x in (row.get("exchanges") or [])]
        self.assertTrue(ex)
        self.assertTrue(all("twin" in x for x in ex))
        self.assertTrue(all(x["twin"]["hops"] >= 1 for x in ex if not x["twin"]["lost"]))
        self.assertEqual(r["eval"]["twin"]["mode"], "fake")
        self.assertTrue(r["eval"]["twin"]["valid"])

    def test_realtime_clock_runs_a_whole_episode(self):
        r = ep(twin="fake", clock="realtime", clock_scale=300.0)
        self.assertTrue(r["trace"])
        clk = r["eval"]["clock"]
        self.assertEqual(clk["mode"], "realtime")
        self.assertGreater(clk["events"], 0)
        self.assertIsNotNone(clk["lag_p99_s"])
        self.assertIn(r["eval"]["end_reason"], ("window", "budget", "goals", None, "all_goals"))

    def test_inet_twin_requires_realtime_clock(self):
        with self.assertRaises(ValueError):
            ep(twin="inet", clock="sim")

    def test_unhealthy_twin_ends_the_episode_as_invalid(self):
        from hdsim.twin import fake as fake_mod
        orig = fake_mod.FakeTwin.health

        async def bad(self):
            return {"ok": False, "reason": "mirror stale d3"}
        fake_mod.FakeTwin.health = bad
        try:
            r = ep(twin="fake")
        finally:
            fake_mod.FakeTwin.health = orig
        self.assertEqual(r["eval"]["end_reason"], "twin_invalid")
        self.assertFalse(r["eval"]["twin"]["valid"])
        self.assertIn("mirror stale", r["eval"]["twin"]["reason"])


if __name__ == "__main__":
    unittest.main()


class EmulatorRadioTest(unittest.TestCase):
    def test_scan_and_sniff_of_a_honeydrone_come_from_the_radio_model_not_the_defender(self):
        """What the attacker's radio receives is physics, not something a honeydrone's model can write. The twin
        answers scan and sniff from the air for every target; the matched emulator cells must split the same way,
        from the emulator's radio model (12/24: an LLM-written scan repeated word for word tripped the repeat block on
        honeydrones only, never on genuine drones, whose emulated signal varies)."""
        from hdsim.console import parse_command
        llm = FakeLLM(seed=2)
        a = make("atk.planner_worker", seed=2, llm=llm, model="m")
        d = make("def.llm_single", seed=2, llm=llm, model="m")
        seen = []
        orig = d.write_response

        async def spy(node, command, *rest):
            seen.append(command.raw)
            return await orig(node, command, *rest)
        d.write_response = spy
        c = {"window_s": 600, "budget": 200, "n_nodes": 8, "honey_ratio": 0.35, "io": "wire"}
        r = asyncio.run(run_episode(c, 2, a, d, llm=llm))
        th = r["eval"]["theta"]
        radio = [x["command"] for row in r["trace"] if th.get(row.get("target")) == "honey"
                 for x in (row.get("exchanges") or []) if x["command"].startswith(("wifi scan", "wifi sniff"))]
        self.assertTrue(radio)                                   # the episode did scan or sniff a honeydrone
        self.assertFalse([s for s in seen if parse_command(s).verb in ("scan", "sniff")])
