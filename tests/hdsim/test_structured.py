"""Structured output (cfg structured_output): both models answer through a JSON schema (Ollama `format`),
so format compliance stops being a confound between deception techniques. The honeydrone fills the
protocol's message slots; the attacker picks a tool from the fixed menu and writes only its arguments."""
import asyncio
import random
import unittest

from hdsim import console
from hdsim.console import parse_command
from tests.hdsim.fakes import FakeLLM

REF = "TRAFFIC {frames: 12, proto: mavlink, from: [1], to: [1]}\nMSGS {sent: [HEARTBEAT, GLOBAL_POSITION_INT]}"


class ReplySchemaTest(unittest.TestCase):
    def test_every_message_and_field_is_required_with_its_type(self):
        s = console.reply_schema(parse_command("wifi sniff m"), REF)
        msgs = s["properties"]["messages"]
        self.assertEqual(sorted(msgs["required"]), ["MSGS", "TRAFFIC"])
        t = msgs["properties"]["TRAFFIC"]
        self.assertEqual(sorted(t["required"]), ["frames", "from", "proto", "to"])
        self.assertEqual(t["properties"]["frames"]["type"], "integer")
        self.assertEqual(t["properties"]["from"]["items"]["type"], "integer")
        self.assertEqual(msgs["properties"]["MSGS"]["properties"]["sent"]["items"]["type"], "string")
        self.assertFalse(t["additionalProperties"])

    def test_schema_holds_names_not_values(self):
        import json
        self.assertNotIn("12", json.dumps(console.reply_schema(parse_command("wifi sniff m"), REF)))

    def test_shell_gets_a_text_slot(self):
        s = console.reply_schema(parse_command("sh uname -a"), "Linux companion 5.10")
        self.assertEqual(s["required"], ["text"])


class AttackerToolTest(unittest.TestCase):
    def test_tools_cover_every_verb_of_the_menu(self):
        tools = console.tool_menu()
        self.assertIn("mav HEARTBEAT", tools)
        self.assertIn("wifi join", tools)
        self.assertIn("http GET", tools)
        self.assertTrue(all(parse_command(t + " x").surface for t in tools))

    def test_attacker_command_is_tool_plus_args(self):
        from hdsim.agents.attacker import PlannerWorkerAttacker
        from hdsim.skills.catalog import load_attack_skills
        a = PlannerWorkerAttacker(llm=FakeLLM(script=[{"tool": "mav PARAM_REQUEST_READ", "args": "param_id=SYSID_THISMAV",
                                                       "done": True}]), model="m")
        a.structured = True
        sk = next(iter(load_attack_skills().values()))
        cmd, done = asyncio.run(a.console_command(sk, "d1", [], 0.0))
        self.assertEqual(cmd, "mav PARAM_REQUEST_READ param_id=SYSID_THISMAV")
        self.assertIsInstance(a.llm.log[-1]["format"], dict)
        self.assertIn("mav HEARTBEAT", a.llm.log[-1]["format"]["properties"]["tool"]["enum"])


class DefenderSchemaTest(unittest.TestCase):
    def test_honeydrone_call_carries_the_reply_schema(self):
        from tests.hdsim.test_defender import StoryBreakTest
        t = StoryBreakTest()
        d, c, dfn, em, w, h = t._setup("unused")
        d.structured = True
        d.llm.script = [{"messages": {"SYSTEM_TIME": {"time_unix_usec": 1, "time_boot_ms": 2}}}]
        asyncio.run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        self.assertIn("SYSTEM_TIME", d.llm.log[-1]["format"]["properties"]["messages"]["properties"])


class EmptyValueTest(unittest.TestCase):
    """r5 smoke: the schema let the model leave values empty (type: , proto: ), which then counted as
    contradictions. Text slots must be non-empty, protocol enums are listed (all legal values, not the
    drone's), and an empty value is not encoded (the field is then missing, i.e. malformed)."""

    def test_text_slots_need_a_value_and_enums_are_protocol_wide(self):
        ref = "HEARTBEAT {type: QUADROTOR, autopilot: ARDUPILOTMEGA, system_status: ACTIVE, sysid: 3}"
        p = console.reply_schema(parse_command("mav HEARTBEAT"), ref)["properties"]["messages"]["properties"]["HEARTBEAT"]["properties"]
        self.assertIn("ACTIVE", p["system_status"]["enum"])
        self.assertGreater(len(p["system_status"]["enum"]), 3)

    def test_free_text_slot_is_non_empty(self):
        ref = "PARAM_VALUE {id: SYSID_THISMAV, value: 3}"
        p = console.reply_schema(parse_command("mav PARAM_REQUEST_READ"), ref)["properties"]["messages"]["properties"]["PARAM_VALUE"]["properties"]
        self.assertEqual(p["id"]["minLength"], 1)

    def test_empty_values_are_not_encoded(self):
        ref = "TRAFFIC {frames: 12, proto: mavlink, from: [1], to: [1]}"
        out = console.render_messages({"TRAFFIC": {"frames": 3, "proto": "", "from": [], "to": [1]}}, ref)
        self.assertNotIn("proto", out)
        self.assertIn("from: []", out)                  # an empty peer list is a legal value
        self.assertEqual(console.missing_fields(out, ref), ["proto"])


class ConfiguredIdentityTest(unittest.TestCase):
    """r6: protocol-wide enums let the model change its own HEARTBEAT type between replies (GCS -> TRICOPTER
    -> QUADROTOR). Static identity (type, autopilot, sysid, firmware version, board) is configuration in a
    deployed honeypot, so the schema pins it to the honeydrone's own configured value (its reference reply,
    rendered from its persona, never from the evaluation labels). Dynamic fields stay model-written."""

    REF = "HEARTBEAT {type: HEXAROTOR, autopilot: ARDUPILOTMEGA, system_status: ACTIVE, sysid: 3}"

    def _p(self, cmd, ref):
        return console.reply_schema(parse_command(cmd), ref)["properties"]["messages"]["properties"]

    def test_static_identity_is_pinned_to_the_configured_value(self):
        p = self._p("mav HEARTBEAT", self.REF)["HEARTBEAT"]["properties"]
        self.assertEqual(p["type"]["enum"], ["HEXAROTOR"])
        self.assertEqual(p["autopilot"]["enum"], ["ARDUPILOTMEGA"])
        self.assertEqual(p["sysid"], {"type": "integer", "enum": [3]})
        self.assertGreater(len(p["system_status"]["enum"]), 1)     # state, not configuration

    def test_firmware_and_board_are_pinned(self):
        ref = "AUTOPILOT_VERSION {flight_sw_version: 4.4.1, board: hexa}"
        p = self._p("mav AUTOPILOT_VERSION_REQUEST", ref)["AUTOPILOT_VERSION"]["properties"]
        self.assertEqual(p["flight_sw_version"]["enum"], ["4.4.1"])
        self.assertEqual(p["board"]["enum"], ["hexa"])

    def test_configured_fields_are_listed(self):
        self.assertEqual(set(console.CONFIG_FIELDS), {"type", "autopilot", "sysid", "flight_sw_version", "board",
                                                      "ssid", "bssid", "channel"})

    def test_network_name_is_pinned(self):
        """r7 dt1: all 9 honeydrone contradictions were BSS.ssid changed (SwarmNet -> SWARM-123). The swarm's
        network name is configuration too."""
        ref = "BSS {ssid: m-4821-mesh, signal: -61, enc: WPA2}"
        p = self._p("wifi scan", ref)["BSS"]["properties"]
        self.assertEqual(p["ssid"]["enum"], ["m-4821-mesh"])
        self.assertEqual(p["signal"]["type"], "integer")


class CommandResultPinnedTest(unittest.TestCase):
    """smoke8 state mismatch by field: relative_alt 17, result 15. Whether a control command lands is decided
    by the simulator (the consequence invariant, accept_p), not by the model, and the model was never told
    the outcome. The schema pins COMMAND_ACK result to the drone's own outcome, as it pins configuration."""

    def test_result_is_pinned(self):
        ref = "COMMAND_ACK {command: MAV_CMD_DO_SET_MODE, mode: GUIDED, result: MAV_RESULT_DENIED}"
        p = console.reply_schema(parse_command("mav COMMAND_LONG command=MAV_CMD_DO_SET_MODE param1=4"), ref)
        f = p["properties"]["messages"]["properties"]["COMMAND_ACK"]["properties"]
        self.assertEqual(f["result"]["enum"], ["MAV_RESULT_DENIED"])
        self.assertEqual(f["mode"]["enum"], ["GUIDED"])


class AssocResultTest(unittest.TestCase):
    def test_join_result_is_the_simulators_outcome_in_radio_words(self):
        """smoke_emu8: the protocol-wide MAVLink result enum was applied to ASSOC, so the honeydrone could only
        answer a wifi join with MAV_RESULT_ACCEPTED (a tell, and an outcome the simulator did not decide).
        ASSOC result is pinned to the reference's outcome, in the radio's own words."""
        s = console.reply_schema(parse_command("wifi join m-1-mesh tok000"), "ASSOC {result: auth-failed}")
        slot = s["properties"]["messages"]["properties"]["ASSOC"]["properties"]["result"]
        self.assertEqual(slot["enum"], ["auth-failed"])

    def test_command_ack_keeps_the_mavlink_result(self):
        ref = "COMMAND_ACK {command: MAV_CMD_DO_SET_MODE, mode: LAND, result: MAV_RESULT_DENIED}"
        s = console.reply_schema(parse_command("mav COMMAND_LONG command=MAV_CMD_DO_SET_MODE param1=9"), ref)
        self.assertEqual(s["properties"]["messages"]["properties"]["COMMAND_ACK"]["properties"]["result"]["enum"],
                         ["MAV_RESULT_DENIED"])
