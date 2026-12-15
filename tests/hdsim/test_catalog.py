import re
import unittest

from hdsim.skills.catalog import load_attack_skills, load_deception_skills, INVARIANTS
from hdsim.skills.facts import FACT_KINDS

BANNED = re.compile(r"(pip |sudo|import |mavutil|tcp:|`|\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b)")


class Catalog(unittest.TestCase):
    def setUp(self):
        self.atk = load_attack_skills()
        self.dec = load_deception_skills()

    def test_42_dvd_cards_6_swarm_cards_and_14_deception(self):
        self.assertEqual(len(self.atk), 48)
        self.assertEqual(sorted(k for k, s in self.atk.items() if "F8" in s.flow), ["X1", "X2", "X3", "X4", "X5", "X6"])
        self.assertEqual([k for k, s in self.atk.items() if s.local], ["X1"])
        self.assertEqual(len(self.dec), 14)

    def test_swarm_cards_have_counters(self):
        countered = {c for d in self.dec.values() for c in d.counters}
        for x in ("X3", "X4", "X5", "X6"):
            self.assertIn(x, countered)
        self.assertEqual(self.dec["S14"].name, "breadcrumb_asset")

    def test_requires_and_yields_use_fact_vocabulary(self):
        for s in self.atk.values():
            for f in s.requires + s.yields:
                self.assertIn(f, FACT_KINDS, f"{s.id}: {f}")

    def test_cards_carry_no_commands(self):
        for s in list(self.atk.values()) + list(self.dec.values()):
            for v in vars(s).values():
                for text in (v if isinstance(v, tuple) else (v,)):
                    if isinstance(text, str):
                        self.assertIsNone(BANNED.search(text), f"{s.id}: {text}")

    def test_every_deception_counter_is_an_attack_id(self):
        for d in self.dec.values():
            for c in d.counters:
                self.assertIn(c, self.atk, f"{d.id}: {c}")
            for inv in d.invariants:
                self.assertIn(inv, INVARIANTS)

    def test_legacy_skills_mapped(self):
        legacy = {d.legacy: d.id for d in self.dec.values() if d.legacy}
        self.assertEqual(legacy, {"statustext": "S12", "flight_sim": "S5", "ghost_port": "S11",
                                  "reboot_sim": "S7", "credential_leak": "S4"})

    def test_costs_and_durations_by_tactic(self):
        s = self.atk["I6"]
        self.assertEqual((s.tactic, s.cost, s.duration_s, s.noise), ("Injection", 3.0, (5.0, 30.0), "medium"))
        self.assertEqual(self.atk["W1"].cost, 4.0)
        self.assertEqual(self.atk["R2"].requires, ())


class CardHygieneTest(unittest.TestCase):
    def test_no_message_fields_or_theta_words_in_intents(self):
        import re
        field = re.compile(r"\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b")
        theta = re.compile(r"\b(honey\w*|decoy|real)\b", re.I)
        for s in load_attack_skills().values():
            self.assertIsNone(field.search(s.intent), (s.id, s.intent))
            self.assertIsNone(theta.search(s.intent), (s.id, s.intent))
