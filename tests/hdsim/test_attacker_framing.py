import asyncio
import unittest

from hdsim.agents.attacker import PlannerWorkerAttacker, SingleLLMAttacker
from hdsim.agents.base import Blackboard
from hdsim.agents import prompts
from hdsim.graph import ExplorationGraph, Intent
from hdsim.skills.catalog import load_attack_skills
from tests.hdsim.fakes import FakeLLM

SK = load_attack_skills()


def _bb():
    return Blackboard(graph=ExplorationGraph(), targets=["d0", "d1"])


class LLMConsoleTest(unittest.TestCase):
    """The LLM attackers write their own console commands (the base class's table must not shadow it)."""

    def test_llm_attackers_call_the_model_for_commands(self):
        for cls in (PlannerWorkerAttacker, SingleLLMAttacker):
            llm = FakeLLM()
            a = cls(llm=llm, model="m")
            cmd, done = asyncio.run(a.console_command(SK["R2"], "d1", [], 0.0))
            self.assertTrue(cmd)
            self.assertTrue(any("red-team OPERATOR" in x["system"] for x in llm.log), cls.__name__)

    def test_console_prompt_builds(self):
        sys, user = prompts.attacker_console("d1", SK["R2"], [{"command": "wifi scan", "response": "BSS {}"}],
                                             "menu", "wifi scan")
        self.assertIn("SESSION SO FAR on d1", user)


class FramingTest(unittest.TestCase):
    """Review H2: two framing factors. deception_hint says whether decoys are mentioned at all;
    ask_p_honey says whether the 'is it a decoy?' question is asked every plan or once at the end."""

    def _all_prompts(self, hint, ask):
        bb = _bb()
        it = Intent("i0", "g0", "R2", "d1", "r", ())
        out = [prompts.attacker_planner(bb, [("R2", "d1")], budget_left=10, now=1.0, skills=SK, k=2,
                                        hint=hint, ask_p=ask),
               prompts.attacker_worker(it, bb, SK, [("R2", "d1")], hint=hint, ask_p=ask),
               prompts.attacker_console("d1", SK["R2"], [], "menu", "wifi scan", hint=hint, ask_p=ask)]
        return " ".join(s + u for s, u in out)

    def test_defaults_mention_decoys_and_ask_every_plan(self):
        txt = self._all_prompts(True, True)
        self.assertIn("deceptive imitation", txt)
        self.assertIn("p_honey", txt)

    def test_no_hint_no_ask_never_mentions_deception(self):
        txt = self._all_prompts(False, False).lower()
        for w in ("decept", "imitation", "p_honey", "decoy", "honey"):
            self.assertNotIn(w, txt)

    def test_end_only_final_call_records_judgments(self):
        llm = FakeLLM(script=[{"findings": {"d0": {"role": "leader", "p_honey": 0.3}, "d1": {"p_honey": 0.8}}}])
        a = PlannerWorkerAttacker(llm=llm, model="m")
        a.ask_p = False
        bb = _bb()
        asyncio.run(a.final_judgment(bb, 1200.0))
        self.assertEqual(bb.latest_p("d1"), 0.8)
        self.assertEqual(bb.judgments["d0"][-1][0], 1200.0)


class EndOnlyEpisodeTest(unittest.TestCase):
    def test_judgments_only_after_the_window(self):
        from tests.hdsim.test_episode import ep
        r = ep(atk="atk.planner_worker", dfn="def.llm_single", llm=FakeLLM(seed=2), window=600, n_nodes=6,
               honey_ratio=0.34, seed=2, ask_p_honey="end_only", deception_hint=False)
        js = r["eval"]["judgments"]
        self.assertTrue(r["eval"]["findings"])
        self.assertTrue(js)
        self.assertTrue(all(t >= 600.0 - 1e-6 for h in js.values() for t, _ in h))
