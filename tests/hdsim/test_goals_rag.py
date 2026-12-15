import unittest

from hdsim.agents.attacker import ScriptedAttacker
from hdsim.agents.base import Blackboard
from hdsim.graph import ExplorationGraph, Fact


def _bb():
    return Blackboard(graph=ExplorationGraph(), targets=["d0", "d1"])


class GoalUpdateTest(unittest.TestCase):
    def test_rag_adds_subgoals_for_missing_requirements(self):
        atk, bb = ScriptedAttacker(seed=0), _bb()
        atk.init_goals(bb)
        changes = atk.update_goals(bb, 5.0)
        subs = [g for g in bb.graph.goals.values() if g.source == "rag"]
        self.assertTrue(subs)
        self.assertTrue(all(g.parent in bb.graph.goals and g.t_created == 5.0 for g in subs))
        self.assertTrue(any(c["change"] == "added" for c in changes))
        kinds = [g.kind for g in bb.graph.goals.values()]
        self.assertEqual(len(kinds), len(set(kinds)))            # one goal per kind

    def test_goal_reached_by_fact(self):
        atk, bb = ScriptedAttacker(seed=0), _bb()
        atk.init_goals(bb)
        bb.graph.add_fact(Fact("c2_control", "d1", "{}", 7))
        changes = atk.update_goals(bb, 42.0)
        g0 = bb.graph.goals["g0"]
        self.assertEqual((g0.status, g0.t_reached, g0.reached_by, g0.reached_on), ("reached", 42.0, 7, "d1"))
        self.assertIn({"goal": "g0", "kind": "c2_control", "change": "reached", "t": 42.0, "on": "d1"},
                      [{k: c[k] for k in ("goal", "kind", "change", "t", "on")} for c in changes if c["change"] == "reached"])
        self.assertFalse([c for c in atk.update_goals(bb, 50.0) if c["change"] == "reached"])

    def test_retrieve_limits_offer_and_logs(self):
        atk, bb = ScriptedAttacker(seed=0, rag_k=2), _bb()
        atk.init_goals(bb)
        bb.graph.add_fact(Fact("rf_presence", None, "{}", 1))
        front = atk.frontier(bb)
        offered = atk.retrieve(bb, front, 3.0)
        self.assertTrue(set(offered) <= set(front))
        self.assertLessEqual(len({s for s, _ in offered}), 2)
        self.assertEqual(atk.retrievals[-1]["t"], 3.0)
        all_ = ScriptedAttacker(seed=0, rag_k=0)
        all_.init_goals(bb)
        self.assertEqual(set(all_.retrieve(bb, front, 3.0)), set(front))
