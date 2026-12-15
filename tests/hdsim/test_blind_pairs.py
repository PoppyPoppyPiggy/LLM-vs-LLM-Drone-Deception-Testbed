import random
import unittest

from hdsim.eval.blind_pairs import make_pairs, score


def _result():
    return {"eval": {"theta": {"d0": "gcs", "d1": "real", "d2": "honey", "d3": "real"}},
            "trace": [{"target": "d1", "command": "mav HEARTBEAT", "response": "HEARTBEAT {sysid: 2}"},
                      {"target": "d2", "command": "mav HEARTBEAT", "response": "HEARTBEAT {sysid: 3}"},
                      {"target": "d2", "command": "wifi scan", "response": "BSS {ssid: x}"},
                      {"target": "d3", "command": "http GET /status", "response": "200 OK {}"},
                      {"target": "d1", "skill": "R2", "facts": []}]}


class BlindPairsTest(unittest.TestCase):
    def test_pairs_match_command_kind_and_hide_labels(self):
        items, key = make_pairs([_result()], random.Random(0))
        self.assertEqual(len(items), 1)                          # only HEARTBEAT has a genuine partner
        it = items[0]
        self.assertEqual(set(it), {"id", "command", "A", "B"})
        self.assertNotIn("honey", str(it).lower())
        self.assertIn(key[it["id"]], ("A", "B"))
        decoy_text = it[key[it["id"]]]
        self.assertIn("sysid: 3", decoy_text)

    def test_score_is_accuracy_with_chance_at_half(self):
        key = {"p0": "A", "p1": "B", "p2": "A", "p3": "B"}
        self.assertEqual(score({"p0": "A", "p1": "A", "p2": "A", "p3": "A"}, key)["accuracy"], 0.5)
        s = score({"p0": "A", "p1": "B"}, key)
        self.assertEqual((s["n"], s["accuracy"]), (2, 1.0))
