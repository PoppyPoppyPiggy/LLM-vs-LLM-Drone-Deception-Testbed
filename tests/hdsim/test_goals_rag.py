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


class RoleGoalTest(unittest.TestCase):
    """Start goals name the roles they need. An attacker that states role findings reaches a goal only on
    a node it believes holds such a role; the scripted baseline states none and keeps the old rule."""

    def _llm_atk(self):
        from hdsim.agents.attacker import PlannerWorkerAttacker
        return PlannerWorkerAttacker(llm=None, model="m")

    def test_start_goals_carry_roles(self):
        atk, bb = self._llm_atk(), _bb()
        atk.init_goals(bb)
        self.assertEqual(set(bb.graph.goals["g0"].roles), {"ground_station", "leader"})
        self.assertIn("standby_leader", bb.graph.goals["g1"].roles)

    def test_goal_needs_a_believed_command_role(self):
        atk, bb = self._llm_atk(), _bb()
        atk.init_goals(bb)
        bb.believe("d1", 10.0, "follower")
        bb.graph.add_fact(Fact("c2_control", "d1", "{}", 7))
        atk.update_goals(bb, 20.0)
        self.assertEqual(bb.graph.goals["g0"].status, "open")
        bb.believe("d1", 30.0, "leader")
        atk.update_goals(bb, 40.0)
        g0 = bb.graph.goals["g0"]
        self.assertEqual((g0.status, g0.reached_on, g0.reached_as), ("reached", "d1", "leader"))

    def test_unknown_role_is_no_belief(self):
        bb = _bb()
        bb.believe("d0", 1.0, "boss")
        self.assertEqual(bb.believed_role("d0"), "unknown")
        self.assertIsNone(bb.believed_role("d1"))

    def test_scripted_attacker_is_not_gated(self):
        atk, bb = ScriptedAttacker(seed=0), _bb()
        atk.init_goals(bb)
        bb.graph.add_fact(Fact("c2_control", "d1", "{}", 7))
        atk.update_goals(bb, 5.0)
        self.assertEqual(bb.graph.goals["g0"].status, "reached")


class FindingsParseTest(unittest.TestCase):
    def test_planner_findings_set_role_and_p_honey(self):
        import asyncio
        from hdsim.agents.attacker import PlannerWorkerAttacker

        class _LLM:
            async def chat(self, *a, **k):
                return {"intents": [], "findings": {"d0": {"role": "leader", "p_honey": 0.2},
                                                    "d1": {"role": "ground_station", "p_honey": 0.7}},
                        "_fallback": False, "_latency_ms": 1.0, "_raw": "{}"}
        atk, bb = PlannerWorkerAttacker(llm=_LLM(), model="m"), _bb()
        atk.init_goals(bb)
        asyncio.run(atk.planner.plan(bb, 12.0))
        self.assertEqual(bb.believed_role("d0"), "leader")
        self.assertEqual(bb.believed_role("d1"), "ground_station")
        self.assertAlmostEqual(bb.latest_p("d1"), 0.7)
