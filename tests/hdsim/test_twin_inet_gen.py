"""Network-twin generator (hdsim/twin/inet_gen.py): offline only, no OMNeT++, Docker or root (AGENTS.md)."""
import contextlib
import io
import ipaddress
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET

from hdsim.twin import inet_gen
from hdsim.twin.compose import deployment

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def scenario(n=4):
    return {k: v for k, v in deployment(n).items() if k != "compose"}


class GeneratorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def gen(self, n=4):
        return inet_gen.generate(scenario(n), self.out)

    def test_writes_every_file(self):
        files = self.gen()
        self.assertEqual(sorted(files), sorted(["TwinSwarm.ned", "ipv4config.xml", "twin.ini", "live.ini",
                                                "offline.ini", "net-up.sh", "net-down.sh"]))
        for name, text in files.items():
            with open(os.path.join(self.out, name)) as f:
                self.assertEqual(f.read(), text)
        self.assertTrue(os.access(os.path.join(self.out, "net-up.sh"), os.X_OK))

    def test_node_names_are_the_gateway_names(self):
        files = self.gen(3)
        ned = files["TwinSwarm.ned"]
        for name in ("gcs", "fc1", "fc2", "fc3"):
            self.assertRegex(ned, re.compile(rf"^\s+{name}: Twin(Gcs|Drone)\b", re.M))
            self.assertRegex(ned, re.compile(rf"^\s+{name}_ctr: TwinContainer\b", re.M))
            self.assertRegex(ned, rf"{name}_ctr\.ethg\+\+ <--> \w+ <--> {name}\.ethg\+\+;")
        self.assertRegex(ned, re.compile(r"^\s+atk: TwinAttacker\b", re.M))
        self.assertIn('*.gateway.hosts = "gcs fc1 fc2 fc3 atk"', files["twin.ini"])

    def test_addresses_and_routes(self):
        files = self.gen(3)
        root = ET.fromstring(files["ipv4config.xml"])
        addr = {(e.get("hosts"), e.get("names")): e.get("address") for e in root.iter("interface")}
        s = scenario(3)
        gcs, drones = s["endpoints"][0], s["endpoints"][1:]
        # the container keeps its own address; its INET stand-in owns the gateway address
        self.assertEqual(addr[("gcs_ctr", "eth0")], gcs["ip"])
        self.assertEqual(addr[("gcs", "eth0")], gcs["gateway"])
        for j, ep in enumerate(drones, start=1):
            name = ep["service"]
            self.assertEqual(addr[(f"{name}_ctr", "eth0")], ep["ip"])
            self.assertEqual(addr[(name, "eth0")], ep["gateway"])
            self.assertEqual(addr[(name, "wlan0")], f"10.40.0.{10 + j}")
            # drone j's own SiK pair: the GCS's wlan[j-1] and the drone's wlan1 on 10.30.j.0/24
            self.assertEqual(addr[("gcs", f"wlan{j - 1}")], f"10.30.{j}.1")
            self.assertEqual(addr[(name, "wlan1")], f"10.30.{j}.2")
        self.assertNotIn(("gcs", f"wlan{len(drones)}"), addr)
        self.assertEqual(addr[("atk", "wlan0")], "10.40.0.250")
        self.assertFalse([k for k in addr if k[0] == "atk" and k[1] != "wlan0"])   # its receivers only listen
        routes = [(r.get("hosts"), r.get("destination"), r.get("gateway"), r.get("interface"))
                  for r in root.iter("route")]
        gnet = ipaddress.ip_interface(f"{gcs['ip']}/{gcs['prefix_len']}").network
        for j, ep in enumerate(drones, start=1):
            dnet = ipaddress.ip_interface(f"{ep['ip']}/{ep['prefix_len']}").network
            self.assertIn((ep["service"], str(gnet.network_address), f"10.30.{j}.1", "wlan1"), routes)
            self.assertIn(("gcs", str(dnet.network_address), f"10.30.{j}.2", f"wlan{j - 1}"), routes)
        # each drone reaches the GCS subnet only over its own pair
        for ep in drones:
            mine = [r for r in routes if r[0] == ep["service"] and r[1] == str(gnet.network_address)]
            self.assertEqual(len(mine), 1)
        # no static route leads the attacker anywhere, and none sends container traffic onto the mesh
        self.assertFalse([r for r in routes if r[0] == "atk"])
        self.assertFalse([r for r in routes if r[3] == "wlan0" and r[0] != "gcs"])

    def test_one_telemetry_channel_per_drone(self):
        n = 9
        ini = self.gen(n)["twin.ini"]
        self.assertIn(f"*.gcs.numWlanInterfaces = {n}", ini)
        self.assertIn('*.gcs.telemetryInterface = "' + " ".join(f"wlan{i}" for i in range(n)) + '"', ini)
        self.assertIn(f"*.atk.numWlanInterfaces = {n + 1}", ini)
        radios = re.search(r'^\*\.atk\.sniff\.radios = "([^"]*)"', ini, re.M).group(1).split()
        self.assertEqual(radios, ["mesh=^.wlan[0].radio"] + [f"telemetry=^.wlan[{j}].radio" for j in range(1, n + 1)])
        freq = {}
        for host, idx, mhz in re.findall(r"^\*\.(\w+)\.wlan\[(\d+)\]\.radio\.centerFrequency = ([\d.]+)MHz$", ini, re.M):
            freq[(host, int(idx))] = float(mhz)
        for j in range(1, n + 1):
            f = 903.0 + 0.5 * (j - 1)
            # the pair's two ends and the attacker's receiver for that channel share the frequency
            self.assertEqual(freq[("gcs", j - 1)], f)
            self.assertEqual(freq[(f"fc{j}", 1)], f)
            self.assertEqual(freq[("atk", j)], f)
        self.assertEqual(len(freq), 3 * n)
        gcs_f = sorted(freq[("gcs", i)] for i in range(n))
        self.assertEqual(len(set(gcs_f)), n)
        # 128 kHz channels 0.5 MHz apart: no overlap, all inside the 902-928 MHz band
        self.assertTrue(all(b - a >= 0.128 for a, b in zip(gcs_f, gcs_f[1:])))
        self.assertTrue(902.0 <= gcs_f[0] - 0.064 and gcs_f[-1] + 0.064 <= 928.0)

    def test_pairs_have_their_own_tdm_clock(self):
        n = 9
        ini = self.gen(n)["twin.ini"]
        epochs = {}
        for host, idx, frac in re.findall(r"^\*\.(\w+)\.wlan\[(\d+)\]\.mac\.tdmEpochFraction = ([\d.]+)$", ini, re.M):
            pair = int(idx) + 1 if host == "gcs" else int(host[2:])
            epochs.setdefault(pair, set()).add(float(frac))
        self.assertEqual(sorted(epochs), list(range(1, n + 1)))
        self.assertTrue(all(len(v) == 1 for v in epochs.values()))          # both radios of a pair agree
        values = sorted(v.pop() for v in epochs.values())
        self.assertTrue(all(0 <= x < 1 for x in values))
        self.assertGreater(min(b - a for a, b in zip(values, values[1:])), 0.5 / n)   # spread, not aligned

    def test_fifty_pairs_fill_the_band(self):
        ini = self.gen(50)["twin.ini"]
        self.assertIn("*.gcs.wlan[49].radio.centerFrequency = 927.5MHz", ini)
        with self.assertRaises(inet_gen.ScenarioError):
            inet_gen.generate(scenario(51), self.out)

    def test_live_binds_each_stand_in_to_its_tap(self):
        files = self.gen(2)
        for ep in scenario(2)["endpoints"]:
            self.assertIn(f'"{ep["tap"]}"', files["live.ini"])
            self.assertIn(ep["mac"], files["twin.ini"])
        self.assertNotIn("device", files["offline.ini"])

    def test_net_up_wires_every_endpoint_without_host_addresses(self):
        up = self.gen(3)["net-up.sh"]
        code = "\n".join(line for line in up.splitlines() if not line.lstrip().startswith("#"))
        for word in ("brctl", "type bridge", "iptables", "nft "):
            self.assertNotIn(word, code)
        self.assertIn("modprobe -a tun sch_ingress cls_matchall act_mirred", up)
        self.assertIn("com.docker.compose.project=hdsim-twin", up)
        for ep in scenario(3)["endpoints"]:
            for word in (ep["tap"], ep["veth_host"], ep["veth_ctr"], ep["mac"], f'{ep["ip"]}/{ep["prefix_len"]}'):
                self.assertIn(word, up)
            self.assertRegex(up, rf"check_no_ip\b[^\n]*\b{ep['tap']}\b")
            self.assertRegex(up, rf"check_no_ip\b[^\n]*\b{ep['veth_host']}\b")

    def test_gcs_keeps_its_management_interface(self):
        up = self.gen(2)["net-up.sh"]
        self.assertIn("10.20.0.0/16 via 10.20.1.254 dev lab0", up)
        self.assertNotRegex(up, r"dev eth0|ip link set eth0|ip addr flush")
        self.assertRegex(up, r"lo\|eth0\|lab0")      # gcs interface whitelist keeps Docker's mgmt eth0
        gcs, drone = scenario(2)["endpoints"][:2]
        self.assertNotRegex(up, rf"default via {re.escape(gcs['gateway'])}")
        self.assertRegex(up, rf"default via {re.escape(drone['gateway'])} dev lab0")

    def test_no_other_project_names(self):
        text = "\n".join(self.gen(3).values()).lower()
        for word in ("tifs", "companion", "ground-control-station", "10.13."):
            self.assertNotIn(word, text)
        base = os.path.join(ROOT, "twin", "omnet")
        for root, dirs, names in os.walk(base):
            dirs[:] = [d for d in dirs if d not in ("generated", "results", "out")]
            for name in names:
                if name.endswith((".ned", ".ini", ".sh", ".h", ".cc")):
                    with open(os.path.join(root, name)) as f:
                        self.assertNotIn("tifs", f.read().lower(), name)

    @unittest.skipIf(shutil.which("bash") is None, "bash not available")
    def test_scripts_parse(self):
        self.gen(3)
        for name in ("net-up.sh", "net-down.sh"):
            r = subprocess.run(["bash", "-n", os.path.join(self.out, name)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_rejects_bad_scenarios(self):
        cases = [
            ("order", lambda s: s["endpoints"].reverse()),
            ("dup", lambda s: s["endpoints"][2].update(service=s["endpoints"][1]["service"])),
            ("atk name", lambda s: s["endpoints"][1].update(service="atk")),
            ("bad name", lambda s: s["endpoints"][1].update(service="fc-1")),
            ("gateway", lambda s: s["endpoints"][1].update(gateway="10.99.0.1")),
            ("overlap", lambda s: s["endpoints"][1].update(ip="10.40.0.2", gateway="10.40.0.254")),
            ("ifname", lambda s: s["endpoints"][1].update(tap="x" * 16)),
            ("mac", lambda s: s["endpoints"][1].update(mac="01:00:00:00:00:01")),
            ("route", lambda s: s["endpoints"][0].update(routes=["10.20.0.0/16 via 10.20.1.254; reboot"])),
        ]
        for label, mutate in cases:
            with self.subTest(label):
                s = scenario(3)
                mutate(s)
                with self.assertRaises(inet_gen.ScenarioError):
                    inet_gen.generate(s, self.out)

    def test_cli(self):
        p = os.path.join(self.out, "scenario.json")
        with open(p, "w") as f:
            json.dump(scenario(2), f)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(inet_gen.main([p, os.path.join(self.out, "o")]), 0)
            self.assertEqual(inet_gen.main([]), 2)
        self.assertTrue(os.path.exists(os.path.join(self.out, "o", "TwinSwarm.ned")))


class RadioValuesTest(unittest.TestCase):
    """spec section 4a item 4 (Yanmaz et al., INFOCOM 2013): fixed before any run, not tuned."""

    def test_cited_values(self):
        with open(os.path.join(ROOT, "twin", "omnet", "radio.ini")) as f:
            ini = f.read()
        for pat in (r'meshMedium\.pathLoss\.typename = "LogDistanceNakagami"',
                    r"referenceLoss = 46\.4dB", r"meshMedium\.pathLoss\.alpha = 2\.03",
                    r"shapeFactor = \$\{nakagamiM=4\.05\}", r"channelNumber = 48",
                    r'opMode = "a"', r"telemetryMedium\.pathLoss\.alpha = 2\.0\b",
                    r"902-928 MHz", r"NETID", r"903 MHz \+ 0\.5 MHz", r"64kbps", r"6566747"):
            self.assertRegex(ini, pat)

    def test_sik_link_layer_values_are_cited(self):
        """Telemetry is SiK's TDM link layer (ArduPilot/SiK source), not CSMA/CA with ACKs."""
        with open(os.path.join(ROOT, "twin", "omnet", "radio.ini")) as f:
            ini = f.read()
        with open(os.path.join(ROOT, "twin", "omnet", "src", "Nodes.ned")) as f:
            nodes = f.read()
        self.assertNotIn("CsmaCaMac", nodes)
        self.assertNotIn("ackTimeout", ini)
        self.assertEqual(len(re.findall(r'mac\.typename = "TwinSikMac"', nodes)), 3)   # drone, GCS, attacker
        self.assertIn("wlan[1..].mac.listenOnly = true", nodes)
        values = {"airRate": "64", "serialSpeed": "57600", "ecc": "false", "mavlinkFraming": "true",
                  "maxWindow": "131", "hopping": "true", "preambleNibbles": "16", "serialInputBuffer": "1850",
                  "serialOutputBuffer": "645"}
        for name, value in values.items():
            self.assertRegex(ini, rf"(?m)^\*\*\.wlan\[\*\]\.mac\.{name} = {value}$")
        for source in ("dc90d9d", "parameters.c:59", "parameters.c:58", "parameters.c:62", "parameters.c:63",
                       "parameters.c:72", "radio_443x.c:857", "serial.c:61", "serial.c:62", "tdm.c:1176-1244",
                       "Firmware User Manual\" V1.5", "TXPOWER 30 dBm"):
            self.assertIn(source, ini)
        self.assertRegex(ini, r"(?m)^\*\.fc\*\.wlan\[1\]\.radio\.transmitter\.preambleDuration = 1ms$")
        self.assertRegex(ini, r"(?m)^\*\.fc\*\.wlan\[1\]\.radio\.transmitter\.headerLength = 40b$")
        self.assertRegex(ini, r"(?m)^\*\.fc\*\.wlan\[1\]\.radio\.transmitter\.power = 1W")

    def test_drone_radio_status_is_cited_and_on_at_the_drone(self):
        """The drone's SiK radio answers the autopilot's HEARTBEAT with RADIO_STATUS (SiK mavlink.c), as SiK's
        MAVLINK=1 default does; it is never on the GCS side, which is hdsim's endpoint."""
        src = os.path.join(ROOT, "twin", "omnet", "src")
        with open(os.path.join(ROOT, "twin", "omnet", "radio.ini")) as f:
            ini = f.read()
        with open(os.path.join(src, "Modules.ned")) as f:
            modules = f.read()
        with open(os.path.join(src, "TwinSikMac.h")) as f:
            header = f.read()
        with open(os.path.join(src, "TwinSikMac.cc")) as f:
            code = f.read()
        self.assertIn("bool injectRadioStatus = default(false);", modules)
        self.assertRegex(ini, r"(?m)^\*\.fc\*\.wlan\[1\]\.mac\.injectRadioStatus = true$")
        self.assertNotRegex(ini, r"(?m)^[^#]*gcs[^#]*injectRadioStatus = true")
        for source in ("packet.c:81-103", "tdm.c:663-667", "mavlink.c", "serial.c:533-538"):
            self.assertIn(source, header)
        self.assertIn("acc(185)", code)                 # RADIO_STATUS CRC_EXTRA
        self.assertIn("'3', 'D', 109", code)            # sysid '3', compid 'D', msgid 109 as SiK sends them

    def test_own_back_to_back_packets_do_not_interfere(self):
        """INET counts a transmitter's previous packet as interference when the later one arrives a few ns early
        (the drone came closer); the telemetry medium ignores overlaps shorter than one bit at 64 kbit/s."""
        with open(os.path.join(ROOT, "twin", "omnet", "radio.ini")) as f:
            ini = f.read()
        self.assertRegex(ini, r"(?m)^\*\.telemetryMedium\.mediumLimitCache\.minInterferenceTime = 10us$")
        self.assertIn("isInterferingTransmission", ini)

    def test_radio_leaves_a_gap_after_its_own_packet(self):
        """A radio's packets reach a receiver in the order and spacing they were sent (INET places a moving
        transmitter's whole packet at its start position), so TwinSikMac keeps a 1 us guard after its own packet."""
        with open(os.path.join(ROOT, "twin", "omnet", "src", "TwinSikMac.h")) as f:
            h = f.read()
        with open(os.path.join(ROOT, "twin", "omnet", "src", "TwinSikMac.cc")) as f:
            cc = f.read()
        self.assertIn("OWN_PACKET_GUARD_S = 1e-6", h)
        self.assertIn("ApskScalarTransmitter.cc:47-48", h)
        self.assertIn("ownGuardUntil = simTime() + OWN_PACKET_GUARD", cc)
        self.assertIn("if (now < ownGuardUntil)", cc)

    def _src(self, name):
        with open(os.path.join(ROOT, "twin", "omnet", "src", name)) as f:
            return f.read()

    def test_gateway_sends_a_frame_reply_frame_by_frame(self):
        """reply.frames (hdsim/twin/protocol.py): each frame its own datagram, back to back, shaped as a MAVLink v2
        frame so the SiK radio frames it; the answer carries lost_frames, delay to the last frame that arrived,
        and lost only when no frame arrived. Without frames the reply is one datagram, as before."""
        gw, app = self._src("TwinGateway.cc"), self._src("TwinProbeApp.cc")
        self.assertIn('answer == "arrived" && m.has("frames")', gw)
        self.assertIn("frames do not add up to bytes", gw)
        self.assertIn("from.app->sendFrame(p.frameKeys[i], dest, f.bytes)", gw)
        self.assertIn("if (p.frames.empty()) {\n        startLeg(key);", gw)
        self.assertIn("isLost = arrived == 0;", gw)
        self.assertIn('",\\"lost_frames\\":["', gw)
        self.assertIn("(p.frames.empty() ? simTime() : p.lastArrival) - p.t0", gw)
        self.assertIn("{0xFD, (uint8_t)(bytes - 12), 0, 0, mavSeq++, 0, 0, 0xFF, 0xFF, 0xFF}", app)
        self.assertIn("head->getByte(0) == 0xFD", app)

    def test_serial_input_fills_at_the_line_rate(self):
        """A datagram's bytes reach the SiK radio's serial input buffer at the serial line rate. It is admitted, or
        overflows the buffer, when its first byte starts to cross the line; a MAVLink frame can be sent once its own
        last byte has arrived and other bytes as they arrive (SiK packet.c:127-160, 311-319, 363-368), not when the
        whole datagram has crossed."""
        mac, h = self._src("TwinSikMac.cc"), self._src("TwinSikMac.h")
        self.assertIn("std::deque<LineEntry> line;", h)
        self.assertIn("line.push_back({packet, std::move(air), now, serialInBusyUntil, start});", mac)
        self.assertIn("splitUnits(id, d.air, e.start);", mac)
        self.assertIn("if (u.availableAt > simTime())", mac)
        self.assertIn("avail = std::min(u.length, arrived - u.offset);", mac)
        upper = mac[mac.index("void TwinSikMac::handleUpperPacket"):mac.index("void TwinSikMac::admit")]
        self.assertNotIn("inputOverflow++", upper)
        admit = mac[mac.index("void TwinSikMac::admit"):]
        self.assertIn("if (queuedBytes + n > rxBufferBytes - 1)", admit[:admit.index("inputOverflow++")])

    def test_sik_link_is_point_to_point(self):
        """A SiK pair is a transparent serial bridge: no address resolution on the air, so the twin's SiK
        interface is point-to-point (a broadcast interface made INET run ARP over it, 120 s cache, 1 s retry)."""
        with open(os.path.join(ROOT, "twin", "omnet", "src", "TwinSikMac.cc")) as f:
            code = f.read()
        self.assertIn("networkInterface->setBroadcast(false);", code)
        self.assertIn("networkInterface->setPointToPoint(true);", code)
        self.assertNotIn("networkInterface->setBroadcast(true);", code)


class OfflineLoadTest(unittest.TestCase):
    """The offline stand-ins send the stream the live twin measured, so an offline run loads each SiK pair as the
    firmware does."""

    def test_drone_stream_is_the_measured_one(self):
        streams = [s.split("@") for s in inet_gen.DRONE_STREAMS.split()]
        self.assertEqual(len(streams), 44)
        self.assertAlmostEqual(sum(float(hz) for _, hz in streams), 68.1, delta=0.05)
        self.assertTrue(all(8 <= int(p) <= 255 and float(hz) > 0 for p, hz in streams))
        mean_frame = sum(float(hz) * (int(p) + 12) for p, hz in streams) / sum(float(hz) for _, hz in streams)
        self.assertTrue(30 < mean_frame < 45, mean_frame)       # MAVLink 2 frames, header and CRC included

    def test_offline_ini_wires_every_pair_both_ways(self):
        with tempfile.TemporaryDirectory() as out:
            sc = scenario(5)
            ini = inet_gen.generate(sc, out)["offline.ini"]
        eps = sc["endpoints"]
        self.assertIn('*.*_ctr.app[0].typename = "TwinMavLoadApp"', ini)
        self.assertIn(f'*.fc*_ctr.app[0].destAddresses = "{eps[0]["ip"]}"', ini)
        self.assertIn(f'*.fc*_ctr.app[0].streams = "{inet_gen.DRONE_STREAMS}"', ini)
        gcs_dests = re.search(r'^\*\.gcs_ctr\.app\[0\]\.destAddresses = "([^"]*)"', ini, re.M).group(1).split()
        self.assertEqual(gcs_dests, [ep["ip"] for ep in eps[1:]])
        self.assertIn(f'*.gcs_ctr.app[0].streams = "{inet_gen.GCS_STREAMS}"', ini)
        self.assertIn("*.gcs_ctr.app[0].sysid = 255", ini)
        for j, ep in enumerate(eps[1:], start=1):
            self.assertIn(f"*.{ep['service']}_ctr.app[0].sysid = {j}", ini)
        self.assertNotIn("UdpBasicApp", ini)


if __name__ == "__main__":
    unittest.main()
