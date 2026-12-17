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
        self.assertEqual(addr[("gcs", "wlan0")], "10.30.0.1")
        for j, ep in enumerate(drones, start=1):
            name = ep["service"]
            self.assertEqual(addr[(f"{name}_ctr", "eth0")], ep["ip"])
            self.assertEqual(addr[(name, "eth0")], ep["gateway"])
            self.assertEqual(addr[(name, "wlan0")], f"10.40.0.{10 + j}")
            self.assertEqual(addr[(name, "wlan1")], f"10.30.0.{10 + j}")
        self.assertEqual(addr[("atk", "wlan0")], "10.40.0.250")
        self.assertNotIn(("atk", "wlan1"), addr)      # its telemetry radio has no address: it only listens
        routes = [(r.get("hosts"), r.get("destination"), r.get("gateway"), r.get("interface"))
                  for r in root.iter("route")]
        gnet = ipaddress.ip_interface(f"{gcs['ip']}/{gcs['prefix_len']}").network
        for j, ep in enumerate(drones, start=1):
            dnet = ipaddress.ip_interface(f"{ep['ip']}/{ep['prefix_len']}").network
            self.assertIn((ep["service"], str(gnet.network_address), "10.30.0.1", "wlan1"), routes)
            self.assertIn(("gcs", str(dnet.network_address), f"10.30.0.{10 + j}", "wlan0"), routes)
        # no static route leads the attacker anywhere, and none sends container traffic onto the mesh
        self.assertFalse([r for r in routes if r[0] == "atk"])
        self.assertFalse([r for r in routes if r[3] == "wlan0" and r[0] != "gcs"])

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
                    r"915MHz", r"64kbps", r"6566747"):
            self.assertRegex(ini, pat)


if __name__ == "__main__":
    unittest.main()
