import re
import unittest

from hdsim.agents import prompts
from hdsim.agents.base import Blackboard, Decision
from hdsim.agents.registry import REGISTRY
from hdsim.graph import ExplorationGraph, Fact, Goal, Intent
from hdsim.skills.catalog import load_attack_skills, load_deception_skills
from hdsim.world import build_world

SK = load_attack_skills()
DS = load_deception_skills()
ATTACKER_BAD = re.compile(r"\b(honey\w*|decoy\w*|fake|real|theta|gcs0|real\d|honey\d)\b", re.I)


def _world_and_bb(seed=5):
    w = build_world(5, 0.4, seed=seed, skills=SK)
    g = ExplorationGraph()
    g.add_goal(Goal("g0", "c2_control", None, None))
    g.add_fact(Fact("rf_presence", None, "y", 0))
    for i, n in enumerate(w.nodes):
        g.add_fact(Fact("drone_located", n.opaque, f"loc{i}", i + 1))
    intent = Intent("i0", "g0", "R5", w.nodes[1].opaque, "look", (1,))
    g.add_intent(intent)
    bb = Blackboard(graph=g, targets=[v["id"] for v in w.public_view()])
    bb.judgments[w.nodes[1].opaque] = [(10.0, 0.4)]
    bb.observations.append({"t": 12.0, "target": w.nodes[1].opaque, "skill": "R5",
                            "wire": "Telemetry -> ok; observed=[]; anomalies=[]", "tells": []})
    return w, bb, intent


class RegistryTest(unittest.TestCase):
    def test_registry_lists_all_policies(self):
        names = {"atk.scripted", "atk.single", "atk.planner_worker", "def.none", "def.dummy",
                 "def.random", "def.rule", "def.oracle", "def.concealed", "def.llm_single",
                 "def.llm_self_review", "def.swarm_pw"} | {f"def.fixed:S{i}" for i in range(1, 13)}
        self.assertTrue(names.issubset(REGISTRY), names - set(REGISTRY))


class PromptTest(unittest.TestCase):
    def _numbers_of_profile(self, w):
        return {f"{p:.3f}" for p in w.profile.values() if p not in (0.0, 0.05)}

    def test_prompts_contain_no_theta_or_profile(self):
        w, bb, intent = _world_and_bb()
        frontier = bb.graph.frontier(SK, bb.targets)
        texts = [*prompts.attacker_planner(bb, frontier, budget_left=150.0, now=30.0),
                 *prompts.attacker_worker(intent, bb, SK, frontier)]
        profile_nums = self._numbers_of_profile(w)
        for t in texts:
            self.assertIsNone(ATTACKER_BAD.search(t), ATTACKER_BAD.search(t))
            for n in w.nodes:
                self.assertNotRegex(t, rf"\b{n.id}\b")
            for num in profile_nums:
                self.assertNotIn(num, t)

    def test_defender_prompts_use_opaque_ids_only(self):
        w, bb, _ = _world_and_bb()
        h = [n for n in w.nodes if n.theta == "honey"][0]
        event = {"node": h.opaque, "skill": SK["I8"], "t": 40.0, "history": ["R5", "R6"]}
        story = {"mission": "m-survey-7", "roles": {h.opaque: "survey"}, "pool_size": 1}
        texts = [*prompts.defender_worker(event, story, DS),
                 *prompts.defender_planner({"story": story, "recent": [event], "assignments": {}})]
        for t in texts:
            for n in w.nodes:
                self.assertNotRegex(t, rf"\b{n.id}\b")
            self.assertNotIn("I8", t)            # defender sees the observed behaviour, not our card id
        self.assertIn(h.opaque, texts[1])

    def test_planner_prompt_lists_only_frontier_cards(self):
        w, bb, _ = _world_and_bb()
        frontier = bb.graph.frontier(SK, bb.targets)
        system, user = prompts.attacker_planner(bb, frontier, budget_left=150.0, now=30.0)
        offered = set(re.findall(r"^- ([A-Z]\d+) ", system + "\n" + user, re.M))
        self.assertEqual(offered, {sid for sid, _ in frontier})
        self.assertNotIn("I7", offered)

    def test_decision_defaults(self):
        d = Decision("R1", "d0")
        self.assertFalse(d.fallback)
        self.assertIsNone(d.p_honey)


if __name__ == "__main__":
    unittest.main()
