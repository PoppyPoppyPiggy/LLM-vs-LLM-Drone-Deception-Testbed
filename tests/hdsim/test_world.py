import unittest

from hdsim.skills.catalog import load_attack_skills
from hdsim.world import build_world, CredentialLedger

SK = load_attack_skills()


class WorldTest(unittest.TestCase):
    def test_n5_has_2_honey_2_real_1_gcs(self):
        w = build_world(5, 0.4, seed=3, skills=SK)
        kinds = sorted(n.theta for n in w.nodes)
        self.assertEqual(kinds, ["gcs", "honey", "honey", "real", "real"])

    def test_n20_ratio(self):
        w = build_world(20, 0.4, seed=3, skills=SK)
        self.assertEqual(sum(n.theta == "honey" for n in w.nodes), 8)
        self.assertEqual(sum(n.theta == "gcs" for n in w.nodes), 1)

    def test_opaque_ids_shuffled_by_seed(self):
        a = [(n.id, n.opaque) for n in build_world(5, 0.4, seed=1, skills=SK).nodes]
        b = [(n.id, n.opaque) for n in build_world(5, 0.4, seed=1, skills=SK).nodes]
        c = [(n.id, n.opaque) for n in build_world(5, 0.4, seed=2, skills=SK).nodes]
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)

    def test_profile_reproducible_and_hidden(self):
        w = build_world(5, 0.4, seed=4, skills=SK)
        self.assertEqual(w.profile, build_world(5, 0.4, seed=4, skills=SK).profile)
        pub = repr(w.public_view())
        for word in ("honey", "real", "gcs", "theta", "profile"):
            self.assertNotIn(word, pub)
        real = [n for n in w.nodes if n.theta == "real"][0]
        vals = [w.profile[(real.id, s)] for s in SK]
        self.assertTrue(all(0.0 <= v <= 0.8 for v in vals))
        self.assertTrue(any(v >= 0.2 for v in vals))

    def test_ledger_cross_node(self):
        led = CredentialLedger()
        tok = led.issue("web_creds", "hA")
        self.assertEqual(led.valid_on(tok, "hB", node_theta="honey", pool={tok}), "accepted")
        self.assertEqual(led.valid_on(tok, "hB", node_theta="honey", pool=set()), "mismatch")
        self.assertEqual(led.valid_on(tok, "r1", node_theta="real", pool={tok}), "rejected")
        own = led.issue("web_creds", "r1")
        self.assertEqual(led.valid_on(own, "r1", node_theta="real", pool=set()), "accepted")
        self.assertNotIn("hA", tok)


class ReconBaseTest(unittest.TestCase):
    def test_passive_recon_usually_works_on_any_drone(self):
        from hdsim.world import RECON_P
        sk = load_attack_skills()
        w = build_world(5, 0.4, seed=2, skills=sk)
        for n in w.nodes:
            if n.theta == "real":
                for sid, s in sk.items():
                    if s.tactic == "Reconnaissance":
                        self.assertEqual(w.profile[(n.id, sid)], RECON_P)
