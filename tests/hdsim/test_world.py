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

    def test_ledger_shared_secret(self):
        w = build_world(5, 0.4, seed=3, skills=SK)
        reals = [n for n in w.nodes if n.theta == "real"]
        h = [n for n in w.nodes if n.theta == "honey"]
        tok = w.ledger.issue("web_creds", reals[0].id)
        self.assertEqual(w.auth(tok, reals[1], pool=set()), "accepted")       # swarm shares its secret
        htok = w.ledger.issue("web_creds", h[0].id)
        self.assertEqual(w.auth(htok, reals[1], pool=set()), "rejected")      # honey-issued token
        self.assertEqual(w.auth(htok, h[1], pool={htok}), "accepted")
        self.assertEqual(w.auth(tok, h[1], pool=set()), "rejected")           # same word for every failure
        self.assertEqual(w.auth(htok, h[0], pool=set()), "accepted")          # own token always works
        self.assertNotIn(h[0].id, htok)


class SwarmTest(unittest.TestCase):
    def test_topology_gcs_leader_followers(self):
        w = build_world(5, 0.4, seed=3, skills=SK)
        roles = sorted((n.theta, n.role) for n in w.nodes)
        self.assertIn(("gcs", "gcs"), roles)
        self.assertIn(("real", "leader"), roles)
        self.assertTrue(all(r in ("follower", "relay", "standby_leader") for t, r in roles if t == "honey"))
        slots = [n.slot for n in w.nodes if n.theta == "real"]
        self.assertEqual(len(slots), len(set(slots)))

    def test_relay_only_followers_at_n10(self):
        w = build_world(10, 0.4, seed=3, skills=SK)
        relays = {n.id for n in w.nodes if n.role == "relay"}
        behind = [n for n in w.nodes if n.relay_via]
        self.assertTrue(relays and behind)
        self.assertTrue(all(n.relay_via in relays for n in behind))

    def test_honey_roles_placement(self):
        w = build_world(5, 0.4, seed=3, skills=SK, honey_roles=("standby_leader", "relay"))
        self.assertEqual(sorted(n.role for n in w.nodes if n.theta == "honey"), ["relay", "standby_leader"])

    def test_swarm_profile_public_and_theta_free(self):
        w = build_world(5, 0.4, seed=3, skills=SK)
        pub = w.swarm.public()
        self.assertEqual(set(pub), {"mission_id", "airframe", "firmware", "n_legs", "leg_period_s"})
        self.assertNotRegex(repr(pub), r"honey|real|theta")
        self.assertEqual(pub, build_world(5, 0.4, seed=3, skills=SK).swarm.public())

    def test_real_drones_have_natural_variation(self):
        fws = []
        for seed in range(60):
            w = build_world(10, 0.4, seed=seed, skills=SK)
            fws += [n.firmware != w.swarm.firmware for n in w.nodes if n.theta == "real"]
        self.assertTrue(0.03 < sum(fws) / len(fws) < 0.2)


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


class DecoyAssetTest(unittest.TestCase):
    def test_world_with_honeydrones_holds_one_hidden_decoy_ground_station(self):
        w = build_world(5, 0.4, seed=3, skills=SK)
        self.assertEqual([(a.role, a.theta, a.hidden) for a in w.assets], [("decoy_gcs", "honey", True)])
        self.assertNotIn(w.assets[0].opaque, [v["id"] for v in w.public_view()])
        self.assertIs(w.by_opaque(w.assets[0].opaque), w.assets[0])
        self.assertEqual(len(w.nodes), 5)                        # the formation itself is unchanged

    def test_no_honeydrones_no_decoy_assets(self):
        self.assertEqual(build_world(5, 0.0, seed=3, skills=SK).assets, [])

    def test_decoy_key_opens_only_decoys(self):
        w = build_world(5, 0.4, seed=3, skills=SK)
        tok = w.ledger.issue("wifi_psk", w.assets[0].id)
        real = next(n for n in w.nodes if n.theta == "real")
        self.assertEqual(w.auth(tok, real, set()), "rejected")
        self.assertEqual(w.auth(tok, w.assets[0], set()), "accepted")


class ProfileStabilityTest(unittest.TestCase):
    def test_swarm_cards_do_not_shift_existing_profiles(self):
        old = {k: v for k, v in SK.items() if k not in ("X3", "X4", "X5", "X6")}
        a, b = build_world(10, 0.3, 5, SK), build_world(10, 0.3, 5, old)
        common = {k: v for k, v in b.profile.items()}
        self.assertEqual({k: a.profile[k] for k in common}, common)


class HoneyRolesTest(unittest.TestCase):
    def test_unknown_honey_role_rejected(self):
        with self.assertRaises(ValueError):
            build_world(10, 0.4, seed=1, skills=SK, honey_roles=("leader",))


class RelayHoneydroneTest(unittest.TestCase):
    """Following Wan et al. (TOIT 2024), a honeydrone may be a decoy that really relays traffic: some
    genuine followers reach the swarm through it, so its radio peers are true, not claimed."""

    def test_default_roles_are_follower_and_relay(self):
        w = build_world(10, 0.3, seed=1, skills=SK)
        self.assertEqual({n.role for n in w.nodes if n.theta == "honey"}, {"follower", "relay"})

    def test_relay_honeydrone_carries_genuine_followers(self):
        w = build_world(10, 0.3, seed=1, skills=SK)
        h = next(n for n in w.nodes if n.theta == "honey" and n.role == "relay")
        carried = [n for n in w.nodes if n.relay_via == h.id]
        self.assertTrue(carried)
        self.assertTrue(all(n.theta == "real" and n.role == "follower" for n in carried))
        self.assertGreaterEqual(h.slot, 0)
        self.assertNotIn(h.slot, {n.slot for n in w.nodes if n.theta == "real"})

    def test_genuine_standby_leader_only_when_honeydrones_may_claim_one(self):
        def has_real_standby(roles, seed):
            w = build_world(10, 0.3, seed=seed, skills=SK, honey_roles=roles)
            return any(n.theta == "real" and n.role == "standby_leader" for n in w.nodes)
        with_claim = [has_real_standby(("follower", "standby_leader"), s) for s in range(40)]
        self.assertTrue(10 < sum(with_claim) < 30)                # about half the swarms
        self.assertFalse(any(has_real_standby(("follower", "relay"), s) for s in range(40)))
