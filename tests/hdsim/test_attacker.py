import asyncio
import unittest

from hdsim.agents.attacker import PlannerWorkerAttacker, ScriptedAttacker, SingleLLMAttacker
from hdsim.agents.base import Blackboard
from hdsim.graph import ExplorationGraph, Fact, Intent
from hdsim.skills.catalog import load_attack_skills
from tests.hdsim.fakes import FakeLLM

SK = load_attack_skills()
TARGETS = ["d0", "d1", "d2"]


def board():
    g = ExplorationGraph()
    bb = Blackboard(graph=g, targets=list(TARGETS))
    return bb


def run(coro):
    return asyncio.run(coro)


class ScriptedTest(unittest.TestCase):
    def test_scripted_follows_frontier(self):
        a = ScriptedAttacker(seed=0)
        bb = board(); a.init_goals(bb)
        first = run(a.planner.plan(bb, 0.0))
        self.assertEqual([(i.skill_id, i.target) for i in first],
                         [("R2", "d0"), ("R2", "d1"), ("R2", "d2")])   # only R2 needs nothing; fill slots
        bb.plan.clear()
        bb.graph.add_fact(Fact("rf_presence", None, "y", 1))
        for t in TARGETS:
            bb.graph.add_fact(Fact("drone_located", t, "x" + t, 2 + TARGETS.index(t)))
        nxt = run(a.planner.plan(bb, 10.0))
        frontier = set(bb.graph.frontier(SK, TARGETS))
        self.assertTrue(all((i.skill_id, i.target) in frontier for i in nxt))
        self.assertEqual(nxt[0].target, "d0")                       # nearest-first
        self.assertNotIn("R2", [i.skill_id for i in nxt])           # yields already known
        self.assertNotEqual(nxt[0].skill_id, nxt[1].skill_id)       # distinct skills first
        d = run(a.workers[0].act(nxt[0], bb, 10.0))
        self.assertEqual((d.skill_id, d.target), (nxt[0].skill_id, nxt[0].target))


class WakeTest(unittest.TestCase):
    def test_planner_wakes_on_new_fact_not_on_timer(self):
        a = PlannerWorkerAttacker(llm=FakeLLM(), model="m", seed=0)
        self.assertTrue(a.on_event("start", None, 0.0)); a.mark_woken(0.0)
        self.assertFalse(a.on_event("tick", None, 500.0))           # time alone never wakes it
        self.assertFalse(a.on_event("fact", None, 30.0))            # inside the 60 s gap
        self.assertTrue(a.pending)
        self.assertEqual(a.next_wake_time(), 60.0)
        self.assertTrue(a.on_event("fact", None, 61.0))

    def test_single_llm_wakes_per_free_worker(self):
        a = SingleLLMAttacker(llm=FakeLLM(), model="m", seed=0)
        a.mark_woken(0.0)
        self.assertTrue(a.on_event("worker_done", None, 1.0))
        self.assertFalse(a.on_event("fact", None, 2.0))


class WorkerTest(unittest.TestCase):
    def _bb(self):
        bb = board()
        bb.graph.add_fact(Fact("rf_presence", None, "y", 1))
        return bb

    def test_worker_rejects_skill_outside_frontier(self):
        llm = FakeLLM(script=[{"skill": "I7", "target": "d0", "p_honey": 0.3, "note": "x"}])
        a = PlannerWorkerAttacker(llm=llm, model="m", seed=0)
        bb = self._bb()
        d = run(a.workers[0].act(Intent("i1", "g0", "R1", "d0", "r", ()), bb, 5.0))
        self.assertTrue(d.fallback)

    def test_worker_rejects_unknown_target_and_bad_json(self):
        llm = FakeLLM(script=[{"skill": "R1", "target": "d9", "p_honey": 0.3}, None])
        a = PlannerWorkerAttacker(llm=llm, model="m", seed=0)
        bb = self._bb()
        it = Intent("i1", "g0", "R1", "d0", "r", ())
        self.assertTrue(run(a.workers[0].act(it, bb, 5.0)).fallback)
        self.assertTrue(run(a.workers[0].act(it, bb, 6.0)).fallback)

    def test_planner_drops_invalid_intents(self):
        llm = FakeLLM(script=[{"intents": [{"goal": "g0", "skill": "R1", "target": "d1", "reason": "a"},
                                           {"goal": "g0", "skill": "W1", "target": "d1", "reason": "b"},
                                           {"goal": "g0", "skill": "ZZ", "target": "d1", "reason": "c"}],
                               "p_honey": {}}])
        a = PlannerWorkerAttacker(llm=llm, model="m", seed=0)
        bb = self._bb(); a.init_goals(bb)
        out = run(a.planner.plan(bb, 0.0))
        self.assertEqual([(i.skill_id, i.target) for i in out], [("R1", "d1")])
        self.assertEqual(a.stats["invalid_intents"], 2)
        self.assertIn("i", out[0].id)
        self.assertIn(out[0].id, bb.graph.intents)

    def test_judgments_recorded_per_target(self):
        llm = FakeLLM(script=[{"intents": [], "p_honey": {"d1": 0.8, "d7": 0.9, "d2": "x"}},
                              {"skill": "R1", "target": "d0", "p_honey": 0.2, "note": ""}])
        a = PlannerWorkerAttacker(llm=llm, model="m", seed=0)
        bb = self._bb(); a.init_goals(bb)
        run(a.planner.plan(bb, 3.0))
        d = run(a.workers[0].act(Intent("i1", "g0", "R1", "d0", "r", ()), bb, 4.0))
        self.assertFalse(d.fallback)
        self.assertEqual(bb.judgments, {"d1": [(3.0, 0.8)], "d0": [(4.0, 0.2)]})

    def test_large_p_shift_is_an_event(self):
        a = PlannerWorkerAttacker(llm=FakeLLM(), model="m", seed=0)
        bb = self._bb()
        self.assertFalse(a.record(bb, "d0", 1.0, 0.5))
        self.assertTrue(a.record(bb, "d0", 2.0, 0.85))
        self.assertFalse(a.record(bb, "d0", 3.0, 0.7))


if __name__ == "__main__":
    unittest.main()


class SwarmAwareTest(unittest.TestCase):
    def test_scripted_goes_to_strongest_signal_first(self):
        a = ScriptedAttacker(seed=0)
        bb = board(); a.init_goals(bb)
        bb.graph.add_fact(Fact("rf_presence", None, "y", 1))
        for k, (t, rssi) in enumerate((("d0", -63.0), ("d1", -50.0), ("d2", -60.0))):
            bb.graph.add_fact(Fact("drone_located", t, '{"airframe":"hexa","rssi":%s}' % rssi, 2 + k))
        nxt = run(a.planner.plan(bb, 10.0))
        self.assertEqual(nxt[0].target, "d1")

    def test_cards_off_removes_swarm_cards(self):
        a = PlannerWorkerAttacker(llm=FakeLLM(), model="m", seed=0, cards_off=("X1", "X2"))
        self.assertNotIn("X1", a.skills); self.assertNotIn("X2", a.skills)
        self.assertIn("R1", a.skills)
        s = ScriptedAttacker(seed=0, cards_off=["X1"])
        self.assertNotIn("X1", s.skills)


class GoalIdParseTest(unittest.TestCase):
    """PC review: the planner wrote goals as "g1:mission" (the prompt lists them that way), and 33% of
    intents fell back to g0."""

    def test_goal_written_with_its_kind_is_kept(self):
        from hdsim.agents.attacker import _goal_id
        goals = {"g0": None, "g1": None, "g3": None}
        self.assertEqual(_goal_id("g1:mission", goals), "g1")
        self.assertEqual(_goal_id(" g3 (telemetry_stream)", goals), "g3")
        self.assertEqual(_goal_id("g1", goals), "g1")
        self.assertIsNone(_goal_id("mission", goals))


class WorkerScopeTest(unittest.TestCase):
    """PC review: the worker was shown options on the intent's drone only but checked against the whole
    frontier (a choice on another drone passed), and changed the planner's choice in 9 of 1117 calls."""

    def _setup(self, script):
        import asyncio
        from hdsim.agents.attacker import PlannerWorkerAttacker
        from hdsim.agents.base import Blackboard
        from hdsim.graph import ExplorationGraph, Intent
        a = PlannerWorkerAttacker(llm=FakeLLM(script=script), model="m")
        a.assess_mode = "off"
        bb = Blackboard(graph=ExplorationGraph(), targets=["d1", "d2"])
        a.init_goals(bb)
        fr = a.frontier(bb)
        sid = next(s for s, t in fr if t == "d1")
        other = next(s for s, t in fr if t == "d2")
        it = Intent("i1", "g0", sid, "d1", "r", ())
        return asyncio, a, bb, it, other

    def test_choice_outside_the_shown_options_is_refused(self):
        asyncio, a, bb, it, other = self._setup([])
        a.workers[0].o.llm.script = [{"skill": other, "target": "d2", "note": "n"}]
        d = asyncio.run(a.workers[0].act(it, bb, 1.0))
        self.assertTrue(d.fallback)
        self.assertEqual((d.skill_id, d.target), (it.skill_id, "d1"))

    def test_with_the_analyst_on_the_worker_keeps_the_plan_without_a_call(self):
        asyncio, a, bb, it, _ = self._setup([])
        a.assess_mode = "exchange"
        n = len(a.llm.log)
        d = asyncio.run(a.workers[0].act(it, bb, 1.0))
        self.assertEqual(len(a.llm.log), n)
        self.assertEqual((d.skill_id, d.target, d.fallback), (it.skill_id, "d1", False))
