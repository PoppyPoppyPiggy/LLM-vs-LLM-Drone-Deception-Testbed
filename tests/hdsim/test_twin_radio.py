"""What the attacker's own radio observes in twin cells: scan from the twin's received power, sniff from frames the
attacker's host really overheard (decoded MAVLink), in the emulator's wire format."""
import unittest

from hdsim.twin.radio_view import render_scan, render_sniff


def _mav_hex(sysid, msg="heartbeat"):
    from pymavlink.dialects.v20 import ardupilotmega as m
    mav = m.MAVLink(None, srcSystem=sysid, srcComponent=1)
    if msg == "heartbeat":
        pkt = m.MAVLink_heartbeat_message(2, 3, 89, 3, 4, 3).pack(mav)
    else:
        pkt = m.MAVLink_global_position_int_message(1, 2, 3, 4, 5, 0, 0, 0, 100).pack(mav)
    return ("0011223344" + bytes(pkt).hex())      # some header bytes before the MAVLink frame


class RadioViewTest(unittest.TestCase):
    def test_scan_reports_the_mesh_at_its_strongest_signal(self):
        out = render_scan([{"node": "fc1", "rssi_dbm": -69.7}, {"node": "fc2", "rssi_dbm": -75.2}], "m-1234-mesh")
        self.assertEqual(out, "BSS {ssid: m-1234-mesh, signal: -69.7, enc: WPA2}")

    def test_scan_with_nothing_heard(self):
        self.assertEqual(render_scan([], "m-1234-mesh"), "(no networks)")

    def test_sniff_decodes_real_frames(self):
        frames = [{"t": 1.0, "hex": _mav_hex(3), "src": "fc3", "dst": "gcs"},
                  {"t": 1.2, "hex": _mav_hex(3, "pos"), "src": "fc3", "dst": "gcs"},
                  {"t": 1.3, "hex": _mav_hex(255), "src": "gcs", "dst": "fc3"},
                  {"t": 1.4, "hex": "deadbeef", "src": "fc1", "dst": "fc2"}]
        out = render_sniff(frames)
        self.assertIn("frames: 4", out)
        self.assertIn("from: [3, 255]", out)
        self.assertIn("HEARTBEAT", out)
        self.assertIn("GLOBAL_POSITION_INT", out)

    def test_sniff_with_nothing_heard(self):
        self.assertIn("frames: 0", render_sniff([]))


if __name__ == "__main__":
    unittest.main()
