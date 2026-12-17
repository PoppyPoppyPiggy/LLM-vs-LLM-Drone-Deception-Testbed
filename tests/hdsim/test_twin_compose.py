"""SITL compose plan: one ArduCopter 4.4.4 container per drone, honeydrone bodies included, neutral names."""
import json
import unittest

from hdsim.skills.catalog import load_attack_skills
from hdsim.twin.compose import FC_IMAGE, FRAMES, plan
from hdsim.world import build_world


def _world(seed=0, n=10):
    return build_world(n, 0.3, seed, load_attack_skills(), honey_roles=("follower", "relay"))


class ComposePlanTest(unittest.TestCase):
    def setUp(self):
        self.w = _world()
        self.drones = [n for n in self.w.nodes if n.role != "gcs"]
        self.honey_slots = {n.id: 7 for n in self.drones if n.theta == "honey"}
        # the caller (episode) gives every drone's slot: genuine from the world, honeydrones from their story
        self.slots = {n.id: self.honey_slots.get(n.id, n.slot) for n in self.drones}
        self.p = plan(self.w, self.slots)

    def test_one_container_per_drone_plus_gcs(self):
        svc = self.p["compose"]["services"]
        self.assertEqual(len(svc), len(self.drones) + 1)
        self.assertIn("gcs", svc)

    def test_image_pinned_by_digest(self):
        for name, s in self.p["compose"]["services"].items():
            if name != "gcs":
                self.assertEqual(s["image"], FC_IMAGE)
                self.assertIn("@sha256:", s["image"])

    def test_names_do_not_reveal_honeydrones(self):
        text = json.dumps(self.p["compose"])
        for word in ("honey", "real", "theta", "decoy"):
            self.assertNotIn(word, text)

    def test_unique_sysids_and_instances(self):
        sysids = [d["sysid"] for d in self.p["drones"]]
        self.assertEqual(len(set(sysids)), len(sysids))
        self.assertNotIn(255, sysids)

    def test_command_sets_frame_sysid_home_and_streams_to_gcs_through_twin(self):
        d = self.p["drones"][0]
        cmd = " ".join(self.p["compose"]["services"][d["service"]]["command"])
        model, frame_class, frame_type = FRAMES[self.w.swarm.airframe]
        self.assertIn(f"--model {model}", cmd)
        self.assertIn(f"--sysid {d['sysid']}", cmd)
        self.assertIn("--home ", cmd)
        self.assertIn("drone.parm", cmd)
        self.assertIn(f"--serial0=udpclient:{self.p['gcs_ip']}:14550", cmd)
        self.assertEqual(d["params"], {"FRAME_CLASS": frame_class, "FRAME_TYPE": frame_type})
        self.assertIn("--speedup 1", cmd)

    def test_each_drone_on_its_own_bridge_routed_by_inet(self):
        nets = self.p["compose"]["networks"]
        for d in self.p["drones"]:
            net = nets[d["network"]]
            self.assertEqual(net["driver_opts"]["com.docker.network.bridge.name"], d["bridge"])
            self.assertTrue(d["tap"].startswith("tap"))
        self.assertEqual(len({d["bridge"] for d in self.p["drones"]}), len(self.p["drones"]))

    def test_honeydrone_body_starts_at_its_story_slot(self):
        from hdsim.twin.gcs import formation_target
        for d in self.p["drones"]:
            node = self.w.by_id(d["node"])
            slot = self.honey_slots[node.id] if node.theta == "honey" else node.slot
            self.assertEqual(d["slot"], slot)
            tgt = formation_target(self.w, slot, 0.0)
            lat, lon = (float(v) for v in d["home"].split(",")[:2])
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
