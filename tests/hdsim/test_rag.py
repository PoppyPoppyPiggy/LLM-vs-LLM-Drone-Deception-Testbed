import unittest

from hdsim.rag import CardIndex, attack_text, deception_text
from hdsim.skills.catalog import load_attack_skills, load_deception_skills


class CardIndexTest(unittest.TestCase):
    def setUp(self):
        self.atk = load_attack_skills()
        self.idx = CardIndex({k: attack_text(v) for k, v in self.atk.items()})

    def test_goal_query_ranks_cards_that_yield_it(self):
        hits = self.idx.search("c2_control", k=5)
        self.assertTrue(hits)
        self.assertIn("c2_control", self.atk[hits[0][0]].yields)

    def test_restrict_and_k(self):
        allowed = {"R1", "R2", "R5"}
        hits = self.idx.search("telemetry stream", k=2, restrict=allowed)
        self.assertLessEqual(len(hits), 2)
        self.assertTrue({h[0] for h in hits} <= allowed)

    def test_deterministic_and_zero_k_means_all(self):
        a = self.idx.search("mission upload", k=0, restrict={"R1", "E1", "E2"})
        b = self.idx.search("mission upload", k=0, restrict={"R1", "E1", "E2"})
        self.assertEqual(a, b)
        self.assertEqual({h[0] for h in a}, {"R1", "E1", "E2"})

    def test_deception_index_finds_counter(self):
        dec = load_deception_skills()
        di = CardIndex({k: deception_text(v) for k, v in dec.items()})
        q = attack_text(self.atk["R5"])
        top = [h[0] for h in di.search(q, k=3)]
        self.assertIn("S1", top)
