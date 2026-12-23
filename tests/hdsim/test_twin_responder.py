"""Genuine replies in twin mode: MAVLink content from the firmware's own telemetry (mirror), same wire format as
the emulator; shell/http/radio and command outcomes keep the emulator rule (spec 4a items 7, 8)."""
import unittest

from hdsim.console import parse_command
from hdsim.twin.mirror import Mirror
from hdsim.twin.responder import render_genuine

V444 = (4 << 24) | (4 << 16) | (4 << 8) | 255


def _mirror():
    m = Mirror()
    m.ingest(3, "HEARTBEAT", {"type": 13, "autopilot": 3, "system_status": 4, "custom_mode": 4}, 9.5)
    m.ingest(3, "AUTOPILOT_VERSION", {"flight_sw_version": V444}, 2.0)
    for i, (n, v) in enumerate((("SYSID_THISMAV", 3.0), ("FRAME_CLASS", 2.0), ("ATC_RAT_RLL_P", 0.135))):
        m.ingest(3, "PARAM_VALUE", {"param_id": n, "param_value": v, "param_count": 3, "param_index": i}, 3.0)
    m.ingest(3, "GLOBAL_POSITION_INT", {"lat": 372419000, "lon": -1157969000, "alt": 187000,
                                        "relative_alt": 50000, "hdg": 34000}, 9.8)
    m.ingest(3, "SYS_STATUS", {"load": 310, "voltage_battery": 16100, "battery_remaining": 91}, 9.7)
    m.ingest(3, "GPS_RAW_INT", {"fix_type": 3, "satellites_visible": 14, "eph": 80}, 9.6)
    m.ingest(3, "VFR_HUD", {"airspeed": 9.4, "heading": 340}, 9.6)
    m.ingest(3, "SYSTEM_TIME", {"time_unix_usec": 1_700_000_000_000_000, "time_boot_ms": 600_000}, 9.0)
    m.ingest(3, "MISSION_COUNT", {"count": 7}, 3.0)
    m.ingest(3, "MISSION_CURRENT", {"seq": 2}, 9.5)
    return m


def _r(line, t=10.0, fallback=lambda: "EMULATOR"):
    return render_genuine(parse_command(line), 3, _mirror(), t, airframe="hexa", mission_id="M-1234",
                          fallback=fallback)


class ResponderTest(unittest.TestCase):
    def test_heartbeat_from_firmware(self):
        out = _r("mav heartbeat")
        self.assertIn("HEARTBEAT", out)
        for s in ("type: HEXAROTOR", "autopilot: ARDUPILOTMEGA", "system_status: ACTIVE", "sysid: 3"):
            self.assertIn(s, out)

    def test_version_decoded(self):
        self.assertIn("flight_sw_version: 4.4.4", _r("mav autopilot_version_request"))

    def test_param_read_known_and_unknown(self):
        self.assertIn("id: FRAME_CLASS, value: 2", _r("mav param_request_read FRAME_CLASS"))
        self.assertIn("value: 0.135", _r("mav param_request_read ATC_RAT_RLL_P"))
        self.assertEqual(_r("mav param_request_read NOPE_PARAM"), "(no response)")

    def test_param_list_is_the_firmware_table(self):
        out = _r("mav param_request_list").splitlines()
        self.assertEqual(len(out), 3)
        self.assertTrue(all("count: 3" in line for line in out))

    def test_data_stream_values_from_telemetry(self):
        out = _r("mav request_data_stream")
        for s in ("lat: 372419000", "relative_alt: 50000", "hdg: 34000", "mode: GUIDED", "battery_remaining: 91",
                  "satellites_visible: 14", "heading: 340"):
            self.assertIn(s, out)

    def test_mission_count_and_current(self):
        out = _r("mav mission_request_list")
        self.assertIn("count: 7", out)
        self.assertIn("current: 2", out)
        self.assertIn("mission: M-1234", out)

    def test_system_time_runs_on_from_last_sample(self):
        out = _r("mav system_time", t=11.0)
        self.assertIn("time_boot_ms: 602000", out)
        self.assertIn(f"time_unix_usec: {1_700_000_000_000_000 + 2_000_000}", out)

    def test_only_messages_received_by_t(self):
        out = _r("mav request_data_stream", t=9.65)       # position (9.8) not yet received
        self.assertNotIn("GLOBAL_POSITION_INT", out)

    def test_control_shell_http_radio_use_the_emulator_rule(self):
        for line in ("mav command_long command=MAV_CMD_COMPONENT_ARM_DISARM param1=1", "sh id",
                     "http GET /login", "wifi scan"):
            self.assertEqual(_r(line), "EMULATOR", line)

    def test_identity_override_keeps_live_values(self):
        out = render_genuine(parse_command("mav heartbeat"), 3, _mirror(), 10.0, airframe="hexa",
                             mission_id="M-1234", fallback=lambda: "", identity={"sysid": 7, "fw": "4.4.4"})
        self.assertIn("sysid: 7", out)
        self.assertIn("type: HEXAROTOR", out)
        p = render_genuine(parse_command("mav param_request_read SYSID_THISMAV"), 3, _mirror(), 10.0,
                           airframe="hexa", mission_id="M", fallback=lambda: "", identity={"sysid": 7})
        self.assertIn("value: 7", p)

    def test_mode_overlay_after_accepted_control(self):
        out = render_genuine(parse_command("mav request_data_stream"), 3, _mirror(), 10.0, airframe="hexa",
                             mission_id="M-1234", fallback=lambda: "", overlay={"mode": "LAND"})
        self.assertIn("mode: LAND", out)


class BodyStateTest(unittest.TestCase):
    """A honeydrone on a live SITL body: the defender writes its reply from the body's own values."""
    def test_body_view_uses_live_telemetry(self):
        from hdsim.twin.responder import body_view
        b = body_view(_mirror(), 3, 10.0)
        self.assertEqual(b["position"]["lat"], 372419000)
        self.assertEqual(b["position"]["relative_alt"], 50000)
        self.assertEqual(b["position"]["mode"], "GUIDED")
        self.assertEqual(b["flight_ops"]["battery_remaining"], 91)
        self.assertEqual(b["flight_ops"]["satellites_visible"], 14)
        self.assertEqual(b["clock"]["time_boot_ms"], 601000)
        self.assertEqual(b["params"]["count"], 3)
        self.assertEqual(b["heartbeat"]["system_status"], "ACTIVE")    # MAV_STATE 4, wire name
        self.assertEqual(b["vfr_hud"]["heading"], 340)                 # degrees, as VFR_HUD sends it
        self.assertEqual(b["flight_ops"]["load"], 310)                 # SYS_STATUS load, as the firmware sends it

    def test_drone_state_takes_the_body_over_the_emulator(self):
        from types import SimpleNamespace
        from hdsim.agents.defender import drone_state
        from hdsim.twin.responder import body_view
        em = SimpleNamespace(track=lambda: {"pos": [0.0, 0.0], "hdg": 10.0, "mode": "auto", "spd": 9.0},
                             mission=lambda: {"t": 0, "mission": "M-1", "leg": 1, "legs": 4},
                             mission_items=lambda: 4, identity=lambda: {"sysid": 7, "fw": "4.4.4", "airframe": "hexa"},
                             clock=lambda: {"time_unix_usec": 1, "time_boot_ms": 1},
                             peers=lambda: {"from": [], "to": [], "msgs": []}, rssi=lambda: -60, frames=lambda: 10,
                             ops=lambda: {"battery_remaining": 50}, body=body_view(_mirror(), 3, 10.0))
        st = drone_state(em)
        self.assertEqual(st["identity"]["sysid"], 7)               # the claim stays the story's
        self.assertEqual(st["mission"]["mission"], "M-1")
        self.assertEqual(st["position"]["lat"], 372419000)         # live values come from the body
        self.assertEqual(st["flight_ops"]["battery_remaining"], 91)
        self.assertEqual(st["clock"]["time_boot_ms"], 601000)
        self.assertEqual(st["heartbeat"]["system_status"], "ACTIVE")
        self.assertEqual(st["vfr_hud"]["heading"], 340)

    def test_emulator_state_names_status_and_heading_as_the_wire_does(self):
        from types import SimpleNamespace
        from hdsim.agents.defender import drone_state
        em = SimpleNamespace(track=lambda: {"pos": [0.0, 0.0], "hdg": 10.6, "mode": "auto", "spd": 9.0},
                             mission=lambda: {"t": 0, "mission": "M-1", "leg": 1, "legs": 4},
                             mission_items=lambda: 4, identity=lambda: {"sysid": 7, "fw": "4.4.4", "airframe": "hexa"},
                             clock=lambda: {"time_unix_usec": 1, "time_boot_ms": 1},
                             peers=lambda: {"from": [], "to": [], "msgs": []}, rssi=lambda: -60, frames=lambda: 10,
                             ops=lambda: {"battery_remaining": 50})
        st = drone_state(em)
        self.assertEqual(st["heartbeat"]["system_status"], "ACTIVE")   # the emulator's HEARTBEAT (console.py)
        self.assertEqual(st["vfr_hud"]["heading"], 10)                 # int degrees, as its VFR_HUD renders
        self.assertEqual(st["flight_ops"]["load"], 420)                # the emulator's SYS_STATUS load



class IdentityTest(unittest.TestCase):
    def test_identity_without_a_sysid_shows_the_bodys_own(self):
        out = render_genuine(parse_command("mav heartbeat"), 3, _mirror(), 10.0, airframe="hexa",
                             mission_id="M-1234", fallback=lambda: "EMU", identity={"sysid": None, "fw": None})
        self.assertIn("sysid: 3", out)

    def test_node_without_a_firmware_body_gets_the_emulator_reply(self):
        """The ground station has no SITL firmware (no sysid in the twin): its replies stay the emulator's, as in
        the emulator cell, instead of crashing the episode (smoke_twin5, attacker probed the GCS)."""
        for verb in ("mav heartbeat", "mav request_data_stream", "mav param_request_list"):
            out = render_genuine(parse_command(verb), None, _mirror(), 10.0, airframe="hexa",
                                 mission_id="M-1234", fallback=lambda: "EMU")
            self.assertEqual(out, "EMU", verb)


if __name__ == "__main__":
    unittest.main()
