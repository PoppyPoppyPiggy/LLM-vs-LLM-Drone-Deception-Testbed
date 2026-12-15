import random
import re
import unittest

from hdsim.graph import ExplorationGraph, Fact
from hdsim.invariants import TELL_OF, InvariantState
from hdsim.observe import Defense, execute
from hdsim.skills.catalog import load_attack_skills
from hdsim.world import build_world

SK = load_attack_skills()


def setup(seed=3):
    w = build_world(5, 0.4, seed=seed, skills=SK)
    honey = [n for n in w.nodes if n.theta == "honey"][0]
    real = [n for n in w.nodes if n.theta == "real"][0]
    return w, honey, real


class ObserveTest(unittest.TestCase):
    def test_unmet_requires_fails_without_facts(self):
        w, h, r = setup()
        obs = execute(SK["I8"], r, w, ExplorationGraph(), None, random.Random(0))
        self.assertFalse(obs.success)
        self.assertEqual(obs.facts, [])
        self.assertEqual(obs.wire, "no response")

    def test_real_success_reveals_yields(self):
        w, h, r = setup()
        w.profile[(r.id, "R6")] = 1.0
        g = ExplorationGraph(); g.add_fact(Fact("telemetry_stream", r.opaque, "s", 1))
        obs = execute(SK["R6"], r, w, g, None, random.Random(0))
        self.assertTrue(obs.success)
        self.assertEqual({k for k, t, v in obs.facts}, {"mavlink_endpoint", "mavlink_version"})
        self.assertTrue(all(t == r.opaque for k, t, v in obs.facts))

    def test_honey_counter_success(self):
        w, h, r = setup()
        g = ExplorationGraph(); g.add_fact(Fact("mavlink_endpoint", h.opaque, "e", 1))
        d = Defense(skill_id="S5", maintained=frozenset(), pool=frozenset())
        for s in range(20):
            self.assertTrue(execute(SK["I8"], h, w, g, d, random.Random(s), inv=InvariantState()).success)

    def test_tell_only_when_probed_and_not_maintained(self):
        w, h, r = setup()
        g = ExplorationGraph(); g.add_fact(Fact("telemetry_stream", h.opaque, "s", 1))
        keep = Defense("S1", frozenset({"physics", "timing"}), frozenset())
        drop = Defense("S1", frozenset(), frozenset())
        self.assertEqual(execute(SK["R7"], h, w, g, keep, random.Random(0), inv=InvariantState()).tells, [])
        tells = execute(SK["R7"], h, w, g, drop, random.Random(0), inv=InvariantState()).tells
        self.assertEqual(set(tells), {TELL_OF["physics"], TELL_OF["timing"]})
        # a skill that probes nothing never yields a tell
        g.add_fact(Fact("mavlink_endpoint", h.opaque, "e", 2))
        self.assertEqual(execute(SK["E2"], h, w, g, drop, random.Random(0), inv=InvariantState()).tells, [])

    def test_cross_node_token_mismatch(self):
        w, h, r = setup()
        h2 = [n for n in w.nodes if n.theta == "honey"][1]
        tok = w.ledger.issue("web_creds", h.id)
        g = ExplorationGraph(); g.add_fact(Fact("web_creds", h.opaque, tok, 1))
        d_nopool = Defense("S8", frozenset({"timing", "cross_node"}), frozenset())
        d_pool = Defense("S8", frozenset({"timing", "cross_node"}), frozenset({tok}))
        o1 = execute(SK["I7"], h2, w, g, d_nopool, random.Random(0), token=tok, inv=InvariantState())
        o2 = execute(SK["I7"], h2, w, g, d_pool, random.Random(0), token=tok, inv=InvariantState())
        self.assertIn("credential_mismatch", o1.tells); self.assertFalse(o1.success)
        self.assertTrue(o2.success); self.assertNotIn("credential_mismatch", o2.tells)
        o3 = execute(SK["I7"], r, w, g, None, random.Random(0), token=tok)
        self.assertFalse(o3.success)

    def test_real_anomalies_are_rare(self):
        w, h, r = setup()
        g = ExplorationGraph(); g.add_fact(Fact("telemetry_stream", r.opaque, "s", 1))
        n = sum(bool(execute(SK["R7"], r, w, g, None, random.Random(s)).tells) for s in range(1000))
        self.assertTrue(20 <= n <= 160, n)

    def test_wire_never_contains_theta_words(self):
        w, h, r = setup()
        rng = random.Random(1)
        g = ExplorationGraph()
        for n in w.nodes:
            for k in ("telemetry_stream", "mavlink_endpoint", "mission", "companion_found", "ros_graph",
                      "web_creds", "firmware_image", "companion_shell"):
                g.add_fact(Fact(k, n.opaque, f"v{k}", rng.randrange(10**6)))
        g.add_fact(Fact("rf_presence", None, "y", 0)); g.add_fact(Fact("wifi_access", None, "y", 0))
        g.add_fact(Fact("mitm_position", None, "y", 0)); g.add_fact(Fact("gcs_located", None, "y", 0))
        bad = re.compile(r"honey|decoy|fake|\breal\b|gcs0|theta", re.I)
        for _ in range(500):
            node = rng.choice(w.nodes); sk = SK[rng.choice(list(SK))]
            d = Defense(rng.choice(["S1", "S5", "S7", None]), frozenset(), frozenset()) if node.theta == "honey" else None
            o = execute(sk, node, w, g, d, rng, inv=InvariantState())
            text = o.wire + " ".join(v for _, _, v in o.facts) + " ".join(o.tells)
            self.assertIsNone(bad.search(text), text)


class ReconOnHoneyTest(unittest.TestCase):
    def test_dummy_and_uncountered_honey_answer_recon_like_a_drone(self):
        from hdsim.world import RECON_P
        w, h, r = setup()
        g = ExplorationGraph()
        n = sum(execute(SK["R2"], h, w, g, None, random.Random(s)).success for s in range(400))
        self.assertAlmostEqual(n / 400, RECON_P, delta=0.07)
        d = Defense("S7", frozenset(), frozenset())       # S7 does not counter R2
        n = sum(execute(SK["R2"], h, w, g, d, random.Random(s), inv=InvariantState()).success for s in range(400))
        self.assertAlmostEqual(n / 400, RECON_P, delta=0.07)
