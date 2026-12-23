"""SITL deployment for the swarm twin.

The containers and their network wiring are set up once (one sudo step); each episode only rewrites small files
that the container's supervisor loop reads, which restarts the firmware with that episode's frame, sysid and home.
"""
import json
import os
import tempfile
import unittest

from hdsim.skills.catalog import load_attack_skills
from hdsim.twin.compose import ARDUCOPTER, FC_IMAGE, FRAMES, deployment, episode_files
from hdsim.twin.gcs import formation_target
from hdsim.world import build_world


def _world(seed=0, n=10):
    return build_world(n, 0.3, seed, load_attack_skills(), honey_roles=("follower", "relay"))


class DeploymentTest(unittest.TestCase):
    def setUp(self):
        self.d = deployment(9)

    def test_fixed_neutral_services(self):
        svc = self.d["compose"]["services"]
        self.assertEqual(sorted(svc), sorted(["gcs"] + [f"fc{i}" for i in range(1, 10)]))
        text = json.dumps(self.d)
        for word in ("honey", "real", "theta", "decoy"):
            self.assertNotIn(word, text)

    def test_image_pinned_and_supervisor_restarts_on_new_generation(self):
        for name, s in self.d["compose"]["services"].items():
            if name == "gcs":
                continue
            self.assertEqual(s["image"], FC_IMAGE)
            self.assertIn("@sha256:", s["image"])
            loop = " ".join(s["command"])
            self.assertIn(ARDUCOPTER, loop)
            self.assertIn("/twin/args", loop)
            self.assertIn("/twin/gen", loop)
            # firmware logs land on the host, where a run can archive or prune them (12/20: 56 GB in containers)
            self.assertEqual(s["volumes"], [f"./episode/{name}:/twin:ro", f"./logs/{name}:/ardupilot/logs"])

    def test_supervisor_stops_the_firmware_when_the_episode_is_closed(self):
        """Empty args = no episode: the supervisor stops the firmware instead of letting it fly and log for
        hours (12/20: SITL left running after a smoke wrote 56 GB of logs and filled the disk)."""
        import os
        import shutil
        import subprocess
        import tempfile
        import time
        from hdsim.twin.compose import ARDUCOPTER, SUPERVISOR, stop_files
        if shutil.which("bash") is None:
            self.skipTest("no bash")
        d = tempfile.mkdtemp()
        twin = os.path.join(d, "episode", "fc1")
        os.makedirs(twin)
        fake = os.path.join(d, "fw.sh")
        with open(fake, "w") as f:
            f.write("#!/bin/sh\nexec sleep 60\n")
        os.chmod(fake, 0o755)
        with open(os.path.join(twin, "args"), "w") as f:
            f.write("-S\n")
        with open(os.path.join(twin, "gen"), "w") as f:
            f.write("1\n")
        script = SUPERVISOR.replace("/twin/", twin + "/").replace(ARDUCOPTER, fake)
        sup = subprocess.Popen(["bash", "-c", script], start_new_session=True)
        try:
            def running():
                return subprocess.run(["pgrep", "-f", "sleep 60", "-P", str(sup.pid)],
                                      capture_output=True).returncode == 0
            t0 = time.time()
            while not running() and time.time() - t0 < 5:
                time.sleep(0.1)
            self.assertTrue(running())
            stop_files(d, ["fc1"])
            t0 = time.time()
            while running() and time.time() - t0 < 5:
                time.sleep(0.1)
            self.assertFalse(running())
        finally:
            import signal
            os.killpg(sup.pid, signal.SIGKILL)       # the supervisor and anything it started, nothing else

    def test_compose_does_not_blank_the_supervisor_shell_variables(self):
        """docker compose interpolates $x in the file: every shell $ must be written $$ (compose turns it back)."""
        import re
        from hdsim.twin.compose import SUPERVISOR
        for name, s in self.d["compose"]["services"].items():
            for part in s.get("command", []):
                self.assertIsNone(re.search(r"(?<!\$)\$(?!\$)", part.replace("$$", "")), (name, part))
                if name != "gcs":
                    self.assertEqual(part.replace("$$", "$"), SUPERVISOR)

    def test_mgmt_network_avoids_ranges_in_use_on_the_experiment_pc(self):
        import ipaddress
        net = ipaddress.ip_network(self.d["compose"]["networks"]["mgmt"]["ipam"]["config"][0]["subnet"])
        in_use = ["172.17.0.0/16", "172.18.0.0/16", "172.19.0.0/16", "172.20.0.0/16", "172.21.0.0/16",
                  "172.22.0.0/16", "172.24.0.0/13", "10.13.0.0/24", "10.31.0.0/16", "10.20.0.0/16",
                  "192.168.0.0/20", "192.168.16.0/20", "192.168.41.0/24"]
        for u in in_use:
            self.assertFalse(net.overlaps(ipaddress.ip_network(u)), u)
        gw = self.d["compose"]["networks"]["mgmt"]["ipam"]["config"][0]["gateway"]
        self.assertIn(f"Address = {gw}", self.d["gcs_conf"])

    def test_firmware_streams_nothing_until_the_ground_station_asks(self):
        """ArduCopter 4.4.4's own SRn_* defaults are 0; the image's drone.parm raises them, frame.parm (loaded last)
        puts them back so the stream rates are the ones the ground station requests."""
        import tempfile
        from hdsim.twin.compose import episode_files
        from hdsim.world import build_world
        from hdsim.skills.catalog import load_attack_skills
        w = build_world(10, 0.35, 0, load_attack_skills(), honey_roles=("follower",))
        drones = [n for n in w.nodes if n.role != "gcs"]
        out = tempfile.mkdtemp()
        files = episode_files(w, {n.id: n.slot for n in drones}, out, 1)
        svc = next(iter(files.values()))["service"]
        text = open(os.path.join(out, "episode", svc, "frame.parm")).read()
        for k in ("RAW_SENS", "EXT_STAT", "RC_CHAN", "RAW_CTRL", "POSITION", "EXTRA1", "EXTRA2", "EXTRA3",
                  "PARAMS", "ADSB"):
            self.assertRegex(text, rf"(?m)^SR0_{k}\s+0(\.0+)?$")
        self.assertIn("FRAME_CLASS", text)

    def test_ground_station_router_has_one_endpoint_per_drone(self):
        """A mavlink-router UDP server endpoint answers only its last peer: each drone gets its own port."""
        import tempfile
        from hdsim.twin.compose import episode_files, drone_port
        from hdsim.world import build_world
        from hdsim.skills.catalog import load_attack_skills
        w = build_world(10, 0.35, 0, load_attack_skills(), honey_roles=("follower",))
        drones = [n for n in w.nodes if n.role != "gcs"]
        out = tempfile.mkdtemp()
        ports = set()
        for f in episode_files(w, {n.id: n.slot for n in drones}, out, 1).values():
            args = open(os.path.join(out, "episode", f["service"], "args")).read()
            self.assertIn(f"--serial0=udpclient:10.20.1.2:{drone_port(f['service'])}", args)
            ports.add(drone_port(f["service"]))
        self.assertEqual(len(ports), len(drones))

    def test_each_drone_link_carries_only_ground_station_traffic(self):
        """A SiK pair joins one drone and the GCS: the router must not forward drone i's telemetry onto drone j's
        link. Per-drone endpoints pass only messages from the GCS's own system id (255)."""
        import configparser, tempfile
        from hdsim.twin.compose import write_deployment, drone_port
        out = tempfile.mkdtemp()
        write_deployment(self.d, out)
        g = self.d["compose"]["services"]["gcs"]
        self.assertEqual(g["command"], ["-c", "/twin-gcs/main.conf"])
        self.assertIn("./gcs:/twin-gcs:ro", g["volumes"])
        cp = configparser.ConfigParser(); cp.optionxform = str
        cp.read(os.path.join(out, "gcs", "main.conf"))
        host = cp["UdpEndpoint host"]
        self.assertEqual((host["Mode"], host["Address"], host["Port"]), ("Normal", "192.168.77.1", "14551"))
        self.assertNotIn("AllowSrcSysOut", host)
        for i in range(1, 10):
            e = cp[f"UdpEndpoint fc{i}"]
            self.assertEqual((e["Mode"], e["Address"], e["Port"]), ("Server", "0.0.0.0", str(drone_port(f"fc{i}"))))
            self.assertEqual(e["AllowSrcSysOut"], "255")

    def test_frame_parm_pins_each_drones_own_sysid(self):
        """drone.parm in the image sets SYSID_THISMAV 1 and is loaded after --sysid: frame.parm (last) must pin it."""
        import tempfile
        from hdsim.twin.compose import episode_files
        from hdsim.world import build_world
        from hdsim.skills.catalog import load_attack_skills
        w = build_world(10, 0.35, 0, load_attack_skills(), honey_roles=("follower",))
        drones = [n for n in w.nodes if n.role != "gcs"]
        out = tempfile.mkdtemp()
        for f in episode_files(w, {n.id: n.slot for n in drones}, out, 1).values():
            text = open(os.path.join(out, "episode", f["service"], "frame.parm")).read()
            self.assertRegex(text, rf"(?m)^SYSID_THISMAV\s+{f['sysid']}(\.0+)?$")

    def test_no_docker_network_on_drones_and_unique_endpoints(self):
        svc = self.d["compose"]["services"]
        self.assertTrue(all(s["network_mode"] == "none" for n, s in svc.items() if n != "gcs"))
        eps = self.d["endpoints"]
        self.assertEqual(len(eps), 10)
        for key in ("tap", "veth_host", "veth_ctr", "mac", "ip"):
            self.assertEqual(len({e[key] for e in eps}), len(eps), key)
        for e in eps:
            self.assertLessEqual(len(e["tap"]), 15)
            self.assertTrue(e["gateway"].endswith(".254"))
            self.assertRegex(e["mac"], r"^02:00(:[0-9a-f]{2}){4}$")

    def test_gcs_routes_swarm_through_the_twin(self):
        g = next(e for e in self.d["endpoints"] if e["service"] == "gcs")
        self.assertIn("10.20.0.0/16 via 10.20.1.254", g["routes"])


class DeploymentCliTest(unittest.TestCase):
    def test_writes_compose_and_scenario(self):
        from hdsim.twin.compose import main
        out = tempfile.mkdtemp()
        self.assertEqual(main(["--drones", "9", "--out", out]), 0)
        sc = json.load(open(os.path.join(out, "scenario.json")))
        self.assertEqual(len(sc["endpoints"]), 10)
        self.assertTrue(os.path.exists(os.path.join(out, "compose.yaml")))
        for name in ["fc%d" % i for i in range(1, 10)]:     # mounts exist before the first episode
            self.assertTrue(os.path.isdir(os.path.join(out, "episode", name)))


class EpisodeFilesTest(unittest.TestCase):
    def setUp(self):
        self.w = _world()
        self.drones = [n for n in self.w.nodes if n.role != "gcs"]
        honey = {n.id: 7 for n in self.drones if n.theta == "honey"}
        self.slots = {n.id: honey.get(n.id, n.slot) for n in self.drones}
        self.tmp = tempfile.mkdtemp()
        self.genuine = [n.id for n in self.drones if n.theta != "honey"]
        self.m = episode_files(self.w, self.slots, self.tmp, generation=3, sysid_first=self.genuine)

    def test_every_drone_gets_a_service_and_unique_sysid(self):
        self.assertEqual(len(self.m), len(self.drones))
        self.assertEqual(len({v["service"] for v in self.m.values()}), len(self.m))
        sysids = [v["sysid"] for v in self.m.values()]
        self.assertEqual(len(set(sysids)), len(sysids))
        self.assertNotIn(255, sysids)

    def test_genuine_sysid_is_slot_plus_one_even_when_a_body_shares_its_slot(self):
        honey = [n for n in self.drones if n.theta == "honey"]
        slots = dict(self.slots, **{honey[0].id: self.w.by_id(self.genuine[0]).slot})
        m = episode_files(self.w, slots, tempfile.mkdtemp(), 1, sysid_first=self.genuine)
        for gid in self.genuine:
            n = self.w.by_id(gid)
            self.assertEqual(m[n.opaque]["sysid"], n.slot + 1)
        self.assertGreaterEqual(m[honey[0].opaque]["sysid"], 100)

    def test_files_hold_frame_sysid_home_and_generation(self):
        model, frame_class, frame_type = FRAMES[self.w.swarm.airframe]
        for opaque, v in self.m.items():
            d = os.path.join(self.tmp, "episode", v["service"])
            args = open(os.path.join(d, "args")).read()
            self.assertIn(f"--model {model}", args)
            self.assertIn(f"--sysid {v['sysid']}", args)
            self.assertIn("-w", args.split())                     # wipe eeprom: no state from the last episode
            self.assertIn("/twin/frame.parm", args)
            self.assertIn(f"--serial0=udpclient:10.20.1.2:{14560 + int(v['service'][2:])}", args)
            self.assertEqual(open(os.path.join(d, "gen")).read().strip(), "3")
            parm = open(os.path.join(d, "frame.parm")).read()
            self.assertIn(f"FRAME_CLASS {frame_class}", parm)
            self.assertIn(f"FRAME_TYPE {frame_type}", parm)

    def test_honeydrone_body_starts_at_its_story_slot(self):
        for n in self.drones:
            v = self.m[n.opaque]
            self.assertEqual(v["slot"], self.slots[n.id])
            tgt = formation_target(self.w, v["slot"], 0.0)
            lat, lon = (float(x) for x in v["home"].split(",")[:2])
            self.assertAlmostEqual(lat, tgt["lat_int"] / 1e7, places=6)
            self.assertAlmostEqual(lon, tgt["lon_int"] / 1e7, places=6)

    def test_planner_never_reads_ground_truth(self):
        import inspect
        import hdsim.twin.compose as c
        self.assertNotIn("theta", inspect.getsource(c))

    def test_all_three_airframes_map_to_sitl_frames(self):
        self.assertEqual(set(FRAMES), {"hexa", "quad-x", "octo"})


if __name__ == "__main__":
    unittest.main()


class LogDirsTest(unittest.TestCase):
    def test_log_folders_exist_before_compose_up(self):
        """docker creates a missing bind-mount source as root, and the firmware (uid 1000) then cannot open its
        dataflash log and exits (smoke_twin10: "Log open fail ... Permission denied"). The deployment writer makes
        every logs/fcN folder as the user first."""
        import tempfile
        from hdsim.twin.compose import main
        out = tempfile.mkdtemp()
        main(["--drones", "3", "--out", out])
        for n in ("fc1", "fc2", "fc3"):
            self.assertTrue(os.path.isdir(os.path.join(out, "logs", n)))
            self.assertEqual(os.stat(os.path.join(out, "logs", n)).st_uid, os.getuid())
