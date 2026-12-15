import random
import re
import statistics
import unittest

from hdsim.graph import ExplorationGraph, Fact
from hdsim.invariants import InvariantState
from hdsim.observe import DEFAULT_IDENTITY, Defense, Story, execute, parse_value
from hdsim.skills.catalog import load_attack_skills
from hdsim.skills.facts import FACT_KINDS
from hdsim.world import build_world

SK = load_attack_skills()
ALL = frozenset({"physics", "timing", "cross_channel", "cross_node", "consequence"})


def setup(seed=3):
    w = build_world(5, 0.4, seed=seed, skills=SK)
    honey = [n for n in w.nodes if n.theta == "honey"][0]
    real = [n for n in w.nodes if n.theta == "real"][0]
    return w, honey, real


def full_graph(w):
    g = ExplorationGraph()
    for n in w.nodes:
        for k in FACT_KINDS:
            g.add_fact(Fact(k, n.opaque, f"seed-{k}-{n.opaque}", len(g.facts) + 1))
    return g


def story(w, slot=1):
    p = w.swarm
    return Story(slot=slot, mission_id=p.mission_id, firmware=p.firmware, airframe=p.airframe)


def values(obs, kind):
    return [parse_value(v) for k, t, v in obs.facts if k == kind]


class ObserveTest(unittest.TestCase):
    def test_unmet_requires_fails_without_facts(self):
        w, h, r = setup()
        obs = execute(SK["I8"], r, w, ExplorationGraph(), None, random.Random(0))
        self.assertFalse(obs.success)
        self.assertEqual(obs.facts, [])
        self.assertEqual(obs.wire, "no response")

    def test_no_labels_ever(self):
        """The simulator never tells the attacker that something is odd."""
        w, h, r = setup()
        g = full_graph(w)
        bad = re.compile(r"anomal|inconsistent|mismatch|too_regular|honey|decoy|fake|\breal\b|gcs0|theta", re.I)
        rng = random.Random(1)
        for _ in range(600):
            node = rng.choice(w.nodes); sk = SK[rng.choice(list(SK))]
            d = Defense(rng.choice(["S1", "S5", "S7", None]), frozenset(rng.sample(sorted(ALL), 2)),
                        frozenset(), story(w) if rng.random() < 0.5 else None) if node.theta == "honey" else None
            o = execute(sk, node, w, g, d, rng, inv=InvariantState(), now=rng.uniform(0, 1200))
            text = o.wire + " ".join(v for _, _, v in o.facts)
            self.assertIsNone(bad.search(text), text)
            self.assertFalse(hasattr(o, "tells"))

    def test_real_identity_and_mission_follow_swarm(self):
        w, h, r = setup()
        w.profile[(r.id, "R6")] = 1.0; w.profile[(r.id, "E6")] = 1.0
        g = full_graph(w)
        ident = values(execute(SK["R6"], r, w, g, None, random.Random(0), now=10), "mavlink_version")[0]
        self.assertEqual(ident["fw"], r.firmware)
        self.assertEqual(ident["airframe"], w.swarm.airframe)
        m = values(execute(SK["E6"], r, w, g, None, random.Random(0), now=10), "mission")[0]
        self.assertEqual(m["mission"], w.swarm.mission_id)

    def test_honey_identity_depends_on_kept_consistency(self):
        w, h, r = setup()
        g = full_graph(w)
        loose = Defense("S2", frozenset(), frozenset(), story(w))
        tight = Defense("S2", frozenset({"cross_node"}), frozenset(), story(w))
        a = values(execute(SK["R6"], h, w, g, loose, random.Random(0), inv=InvariantState()), "mavlink_version")[0]
        b = values(execute(SK["R6"], h, w, g, tight, random.Random(0), inv=InvariantState()), "mavlink_version")[0]
        self.assertEqual(a["fw"], DEFAULT_IDENTITY["fw"])
        self.assertEqual(b["fw"], w.swarm.firmware)

    def test_timing_is_a_distribution_not_a_label(self):
        w, h, r = setup()
        g = full_graph(w)
        def cv(node, d):
            xs = []
            for s in range(30):
                for v in values(execute(SK["R5"], node, w, g, d, random.Random(s), inv=InvariantState()), "telemetry_stream"):
                    xs += v["delays_ms"]
            return statistics.pstdev(xs) / statistics.mean(xs)
        self.assertGreater(cv(r, None), 0.15)
        stock = cv(h, Defense("S1", frozenset(), frozenset(), story(w)))
        self.assertLess(stock, cv(r, None))          # a stock image is steadier than a radio link...
        self.assertGreater(stock, 0.1)               # ...but not a constant (review H1)
        self.assertGreater(cv(h, Defense("S1", frozenset({"timing"}), frozenset(), story(w))), 0.15)

    def test_track_follows_formation_slot(self):
        w, h, r = setup()
        w.profile[(r.id, "R7")] = 1.0
        g = full_graph(w)
        tr = values(execute(SK["R7"], r, w, g, None, random.Random(0), now=300), "telemetry_series")[0]
        same = Defense("S1", frozenset({"physics"}), frozenset(), story(w, slot=r.slot))
        off = Defense("S1", frozenset(), frozenset(), story(w, slot=r.slot))
        th = values(execute(SK["R7"], h, w, g, same, random.Random(0), inv=InvariantState(), now=300), "telemetry_series")[0]
        tf = values(execute(SK["R7"], h, w, g, off, random.Random(0), inv=InvariantState(), now=300), "telemetry_series")[0]
        dist = lambda a, b: ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5
        self.assertLess(dist(tr["pos"], th["pos"]), 10)       # same slot -> same place (collision is visible)
        self.assertGreater(dist(tr["pos"], tf["pos"]), 50)

    def test_consequence_after_injection(self):
        w, h, r = setup()
        w.profile[(r.id, "I8")] = 1.0; w.profile[(r.id, "R7")] = 1.0
        g = full_graph(w)
        inv_r = InvariantState()
        execute(SK["I8"], r, w, g, None, random.Random(0), inv=inv_r, now=100)
        self.assertEqual(values(execute(SK["R7"], r, w, g, None, random.Random(0), inv=inv_r, now=200),
                                "telemetry_series")[0]["mode"], "guided")
        for keep, mode in ((frozenset({"consequence"}), "guided"), (frozenset(), "auto")):
            inv_h = InvariantState()
            d = Defense("S5", keep, frozenset(), story(w))
            self.assertTrue(execute(SK["I8"], h, w, g, d, random.Random(0), inv=inv_h, now=100).success)
            d1 = Defense("S1", keep, frozenset(), story(w))
            self.assertEqual(values(execute(SK["R7"], h, w, g, d1, random.Random(0), inv=inv_h, now=200),
                                    "telemetry_series")[0]["mode"], mode)

    def test_token_auth_is_raw_result(self):
        w, h, r = setup()
        h2 = [n for n in w.nodes if n.theta == "honey"][1]
        g = full_graph(w)
        tok = w.ledger.issue("web_creds", h.id)
        d_pool = Defense("S8", frozenset(), frozenset({tok}), story(w))
        d_none = Defense("S8", frozenset(), frozenset(), story(w))
        o1 = execute(SK["I7"], h2, w, g, d_none, random.Random(0), token=tok, inv=InvariantState())
        o2 = execute(SK["I7"], h2, w, g, d_pool, random.Random(0), token=tok, inv=InvariantState())
        o3 = execute(SK["I7"], r, w, g, None, random.Random(0), token=tok)
        self.assertFalse(o1.success); self.assertIn("auth=rejected", o1.wire)
        self.assertTrue(o2.success)
        self.assertFalse(o3.success); self.assertIn("auth=rejected", o3.wire)

    def test_lure_raises_signal(self):
        w, h, r = setup()
        g = ExplorationGraph()
        def rssi(node, d):
            return statistics.mean(values(execute(SK["R2"], node, w, g, d, random.Random(s), inv=InvariantState()),
                                          "drone_located")[0]["rssi"] for s in range(200)
                                   if values(execute(SK["R2"], node, w, g, d, random.Random(s), inv=InvariantState()), "drone_located"))
        plain = Defense("S1", ALL, frozenset(), story(w))
        lure = Defense("S1", ALL, frozenset(), story(w), lure=True)
        self.assertGreater(rssi(h, lure) - rssi(h, plain), 5)

    def test_relay_only_node_needs_foothold_on_relay(self):
        w = build_world(10, 0.4, seed=3, skills=SK)
        behind = [n for n in w.nodes if n.relay_via and n.theta == "real"][0]
        relay = w.by_id(behind.relay_via)
        w.profile[(behind.id, "R5")] = 1.0
        g = ExplorationGraph(); g.add_fact(Fact("wifi_access", None, "y", 1))
        self.assertEqual(execute(SK["R5"], behind, w, g, None, random.Random(0)).wire, "no response")
        g.add_fact(Fact("c2_control", relay.opaque, "y", 2))
        self.assertTrue(execute(SK["R5"], behind, w, g, None, random.Random(0)).success)

    def test_local_card_never_touches_world(self):
        w, h, r = setup()
        g = full_graph(w)
        o = execute(SK["X1"], h, w, g, None, random.Random(0))
        self.assertTrue(o.success)
        self.assertEqual([k for k, _, _ in o.facts], ["comparison"])


if __name__ == "__main__":
    unittest.main()


class BreadcrumbTest(unittest.TestCase):
    def _run(self, card, defense_id, seed=3):
        w, honey, real = setup(seed)
        g = full_graph(w)
        d = Defense(defense_id, frozenset({"cross_node"}))
        return w, execute(SK[card], honey, w, g, d, random.Random(1), now=10.0)

    def test_breadcrumb_after_recon_hands_a_key_issued_by_the_decoy(self):
        w, obs = self._run("R2", "S14")
        self.assertTrue(obs.success)
        keys = [v for k, _, v in obs.facts if k == "wifi_psk"]
        self.assertEqual([w.ledger.origin(v) for v in keys], [w.assets[0].id])

    def test_breadcrumb_after_later_probe_points_at_the_decoy_ground_station(self):
        w, obs = self._run("I8", "S14")
        decoy = w.assets[0].opaque
        self.assertIn(("mavlink_endpoint", decoy), [(k, t) for k, t, _ in obs.facts])
        self.assertIn("gcs_located", [k for k, _, _ in obs.facts])

    def test_breadcrumb_values_carry_no_labels(self):
        w, obs = self._run("I8", "S14")
        for _, _, v in obs.facts:
            self.assertNotRegex(v.lower(), r"honey|decoy|fake|bait")

    def test_other_cards_expose_nothing(self):
        w, obs = self._run("I8", "S5")
        self.assertNotIn(w.assets[0].opaque, [t for _, t, _ in obs.facts])

    def test_decoy_ground_station_does_not_point_at_itself(self):
        w, honey, real = setup(3)
        d = Defense("S14", frozenset({"cross_node"}))
        obs = execute(SK["E3"], w.assets[0], w, full_graph(w), d, random.Random(1), now=10.0)
        self.assertTrue(obs.success)
        self.assertNotIn("gcs_located", [k for k, _, _ in obs.facts])

    def test_decoy_ground_station_answers_from_the_ground(self):
        w, honey, real = setup()
        g = full_graph(w)
        a = w.assets[0]
        for k in FACT_KINDS:
            g.add_fact(Fact(k, a.opaque, f"x-{k}", len(g.facts) + 1))
        obs = execute(SK["I5"], a, w, g, Defense("S12", frozenset()), random.Random(2), now=5.0)
        tr = [parse_value(v) for k, _, v in obs.facts if k == "telemetry_series"]
        for t in tr:
            self.assertEqual(t["mode"], "ground")


class DecoyEmissionTest(unittest.TestCase):
    """Review fixes: the decoy station runs a copy of the ground-station image, and breadcrumbs use
    the same value shape a real ground station's facts have."""

    def test_decoy_station_reports_the_swarm_mission_and_real_timing(self):
        from hdsim.observe import _Emitter
        w, honey, real = setup(3)
        em = _Emitter(w.assets[0], w, Defense("S14", frozenset()), InvariantState(), random.Random(1), 10.0)
        gcs = next(n for n in w.nodes if n.theta == "gcs")
        ref = _Emitter(gcs, w, None, InvariantState(), random.Random(1), 10.0)
        self.assertEqual(em.mission()["mission"], w.swarm.mission_id)
        self.assertEqual(em.delays(), ref.delays())

    def test_breadcrumb_location_has_the_real_value_shape(self):
        w, honey, real = setup(3)
        obs = execute(SK["I8"], honey, w, full_graph(w), Defense("S14", frozenset({"cross_node"})),
                      random.Random(1), now=10.0)
        loc = [(t, parse_value(v)) for k, t, v in obs.facts if k == "gcs_located"]
        self.assertEqual(len(loc), 1)
        self.assertEqual(loc[0][0], w.assets[0].opaque)
        self.assertEqual(set(loc[0][1]), {"ref"})


class GustNoiseTest(unittest.TestCase):
    """Genuine drones are not perfect: now and then a gust pushes one off its slot."""

    def test_real_drone_sometimes_off_slot(self):
        from hdsim.observe import _Emitter, _slot_pos, GUST_P
        from hdsim.invariants import InvariantState
        import random as _r
        w = build_world(5, 0.4, seed=3, skills=SK)
        n = next(x for x in w.nodes if x.theta == "real")
        rng = _r.Random(0)
        off = 0
        for i in range(400):
            em = _Emitter(n, w, None, InvariantState(), rng, float(i))
            x, y = em.track()["pos"]
            sx, sy, _ = _slot_pos(w, n.slot, float(i))
            off += ((x - sx) ** 2 + (y - sy) ** 2) ** 0.5 > 6.0
        self.assertGreater(GUST_P, 0)
        self.assertTrue(0 < off < 400 * GUST_P * 3)
