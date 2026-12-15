import unittest

from hdsim.graph import ExplorationGraph, Fact, Goal, Intent
from hdsim.skills.catalog import load_attack_skills


class Graph(unittest.TestCase):
    def setUp(self):
        self.skills = load_attack_skills()
        self.g = ExplorationGraph()

    def test_frontier_gates_on_requires(self):
        self.g.add_fact(Fact("rf_presence", None, "yes", 1))
        ids = {s for s, _ in self.g.frontier(self.skills, ["d0", "d1"])}
        self.assertTrue({"R1", "R2", "D1"} <= ids)
        self.assertNotIn("I8", ids)

    def test_frontier_per_target(self):
        self.g.add_fact(Fact("mavlink_endpoint", "d1", "ep", 2))
        pairs = set(self.g.frontier(self.skills, ["d0", "d1"]))
        self.assertIn(("I8", "d1"), pairs)
        self.assertNotIn(("I8", "d0"), pairs)

    def test_duplicate_fact_ignored(self):
        self.assertTrue(self.g.add_fact(Fact("params", "d0", "v", 3)))
        self.assertFalse(self.g.add_fact(Fact("params", "d0", "v", 4)))

    def test_lineage_counts_descendants(self):
        self.g.add_goal(Goal("g0", "c2_control", None, None))
        self.g.add_fact(Fact("telemetry_stream", "d0", "s", 7))
        a = Intent("iA", "g0", "R6", "d0", "fingerprint", (7,))
        self.g.add_intent(a)
        self.g.add_fact(Fact("mavlink_endpoint", "d0", "ep", 9), intent_id="iA")
        b = Intent("iB", "g0", "I8", "d0", "inject", (9,))
        self.g.add_intent(b)
        c = Intent("iC", "g0", "R2", "d1", "unrelated", ())
        self.g.add_intent(c)
        self.assertEqual({i.id for i in self.g.descendants_of_facts({7})}, {"iA", "iB"})

    def test_summary_lists_facts_and_goals(self):
        self.g.add_goal(Goal("g0", "c2_control", None, None))
        self.g.add_fact(Fact("params", "d2", "p", 5))
        s = self.g.summary()
        self.assertIn("params@d2", s)
        self.assertIn("c2_control", s)


class TransferableCredentialTest(unittest.TestCase):
    def test_web_creds_from_one_drone_open_frontier_on_others(self):
        from hdsim.skills.catalog import load_attack_skills
        sk = load_attack_skills()
        g = ExplorationGraph()
        g.add_fact(Fact("web_creds", "d1", "tok000", 1))
        pairs = g.frontier({"I7": sk["I7"]}, ["d1", "d2"])
        self.assertEqual(sorted(pairs), [("I7", "d1"), ("I7", "d2")])
        self.assertTrue(g.known("web_creds", "d2"))
        self.assertFalse(g.known("companion_found", "d2"))
