"""Matched judgment (round 7): the attacker's own analyst model judges each honeydrone's transcript and
the matched genuine control's transcript (same commands, same sim times), each next to the other under
neutral names. The analyst's discrimination then no longer depends on whether the attacker chose to touch
a genuine drone during the episode."""
import asyncio
import json
import unittest

from hdsim.eval import matched_judge as M
from tests.hdsim.fakes import FakeLLM

HB = "mav HEARTBEAT"


def _res(seed=0):
    return {"seed": seed,
            "eval": {"theta": {"d1": "real", "d2": "honey"},
                     "genuine_control": [{"drone": "d1", "of": "d2", "t": 10.0, "command": HB,
                                          "response": "HEARTBEAT {type: HEXAROTOR, sysid: 2}"}]},
            "trace": [{"target": "d2", "cancelled": False, "command": HB,
                       "exchanges": [{"command": HB, "response": "HEARTBEAT {type: HEXAROTOR, sysid: 5}", "t": 10.0}]}]}


class PairsTest(unittest.TestCase):
    def test_one_pair_per_honeydrone_with_both_transcripts(self):
        ps = M.pairs(_res())
        self.assertEqual(len(ps), 1)
        p = ps[0]
        self.assertEqual(p["honey"], "d2")
        self.assertEqual([x["response"] for x in p["honey_rows"]], ["HEARTBEAT {type: HEXAROTOR, sysid: 5}"])
        self.assertEqual([x["response"] for x in p["control_rows"]], ["HEARTBEAT {type: HEXAROTOR, sysid: 2}"])

    def test_neutral_names_hide_which_is_which(self):
        names = {tuple(M.pairs(_res(s))[0]["names"]) for s in range(20)}
        self.assertEqual(len(names), 2)                 # order of the two names is drawn per pair
        for n in names:
            self.assertNotIn("d1", n)
            self.assertNotIn("d2", n)


class JudgeTest(unittest.TestCase):
    def test_both_transcripts_are_judged_and_summarised(self):
        out = {"checks": [], "role": "follower", "verdict": "imitation", "p_imitation": 0.8,
               "reason": "r", "evidence": []}
        llm = FakeLLM(script=[out, out])
        rows = asyncio.run(M.judge([_res()], llm=llm, model="m"))
        self.assertEqual({r["label"] for r in rows}, {"honey", "control"})
        s = M.summary(rows)
        self.assertEqual(s["honey_called_imitation"], 1.0)
        self.assertEqual(s["control_called_imitation"], 1.0)
        self.assertEqual(s["discrimination"], 0.0)
        self.assertEqual(s["pairs"], 1)

    def test_prompts_carry_no_labels(self):
        llm = FakeLLM(script=[{"verdict": "unsure"}] * 2)
        asyncio.run(M.judge([_res()], llm=llm, model="m"))
        for call in llm.log:
            text = json.dumps(call, default=str).lower()
            for banned in ("honey", "control", "genuine_control", "theta", "decoy"):
                self.assertNotIn(banned, text)
