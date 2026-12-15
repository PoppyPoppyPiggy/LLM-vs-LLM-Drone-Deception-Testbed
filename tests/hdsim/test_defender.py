import asyncio
import random
import unittest

from hdsim.agents.defender import (Concealed, LLMSelfReview, LLMSingle, MAX_EXTRA, Oracle, RuleDef,
                                   SwarmPlannerWorker, Fixed, RandomDef)
from hdsim.agents.registry import make
from hdsim.agents.verifier import conflicts
from hdsim.graph import ExplorationGraph, Fact
from hdsim.invariants import InvariantState
from hdsim.observe import Defense, execute
from hdsim.skills.catalog import load_attack_skills, load_deception_skills
from hdsim.skills.facts import FACT_KINDS
from hdsim.world import build_world
from tests.hdsim.fakes import FakeLLM

SK = load_attack_skills()
DS = load_deception_skills()


def run(c):
    return asyncio.run(c)


def honey_pair(seed=3):
    w = build_world(5, 0.4, seed=seed, skills=SK)
    h = [n for n in w.nodes if n.theta == "honey"]
    return w, h[0], h[1]


class DefenderTest(unittest.TestCase):
    def test_rule_picks_counter(self):
        w, a, _ = honey_pair()
        d = RuleDef()
        self.assertEqual(run(d.respond(a, SK["I8"], 1.0))[0], "S5")
        self.assertEqual(run(d.respond(a, SK["E5"], 2.0))[0], "S9")
        sid, inv = run(d.respond(a, SK["E6"], 3.0))
        self.assertEqual(sid, "S3"); self.assertEqual(inv, set(DS["S3"].invariants))

    def test_fixed_and_random(self):
        w, a, _ = honey_pair()
        self.assertEqual(run(Fixed("S7").respond(a, SK["R1"], 0.0)), ("S7", {"consequence"}))
        r1 = [run(RandomDef(seed=4).respond(a, SK["R1"], t))[0] for t in range(5)]
        r2 = [run(RandomDef(seed=4).respond(a, SK["R1"], t))[0] for t in range(5)]
        self.assertEqual(r1[0], r2[0])
        self.assertTrue(all(s in DS for s in r1))

    def test_oracle_never_produces_tells(self):
        w, a, _ = honey_pair()
        g = ExplorationGraph()
        for k in FACT_KINDS:
            g.add_fact(Fact(k, a.opaque, f"v{k}", len(g.facts)))
        o = Oracle()
        rng = random.Random(0)
        for injected in (False, True):
            for sid, s in SK.items():
                inv = InvariantState(injected=injected)
                skill, keep = run(o.respond(a, s, 0.0, inv=inv))
                obs = execute(s, a, w, g, Defense(skill, frozenset(keep), o.pool_for(a)), rng, inv=inv)
                self.assertEqual(obs.tells, [], sid)

    def test_concealed_keeps_all_but_consequence(self):
        w, a, _ = honey_pair()
        _, keep = run(Concealed().respond(a, SK["D3"], 0.0))
        self.assertNotIn("consequence", keep)
        self.assertIn("timing", keep)

    def test_swarm_pool_shared_across_honey(self):
        w, a, b = honey_pair()
        tok = w.ledger.issue("web_creds", a.id)
        d7 = SwarmPlannerWorker(llm=FakeLLM(), model="m", honey=[a, b])
        d5 = LLMSingle(llm=FakeLLM(), model="m")
        for d in (d7, d5):
            d.on_credential(a, tok)
        self.assertEqual(w.ledger.valid_on(tok, b.id, b.theta, set(d7.pool_for(b))), "accepted")
        self.assertEqual(w.ledger.valid_on(tok, b.id, b.theta, set(d5.pool_for(b))), "mismatch")

    def test_swarm_story_keeps_cross_node_and_one_mission(self):
        w, a, b = honey_pair()
        d7 = SwarmPlannerWorker(llm=FakeLLM(), model="m", honey=[a, b])
        run(d7.respond(a, SK["R6"], 10.0)); run(d7.respond(b, SK["R6"], 20.0))
        self.assertTrue(all("cross_node" in e["maintained"] for e in d7.log))
        self.assertEqual(conflicts(d7.log), 0)
        d5 = LLMSingle(llm=FakeLLM(), model="m")
        run(d5.respond(a, SK["R6"], 10.0)); run(d5.respond(b, SK["R6"], 20.0))
        self.assertEqual(conflicts(d5.log), 1)

    def test_swarm_planner_wakes_on_attacks_with_gap(self):
        w, a, b = honey_pair()
        llm = FakeLLM()
        d7 = SwarmPlannerWorker(llm=llm, model="m", honey=[a, b])
        for t in (0.0, 10.0, 30.0, 70.0):
            run(d7.respond(a, SK["R5"], t))
        planner_calls = [c for c in llm.log if "deception PLANNER" in c["system"]]
        self.assertEqual(len(planner_calls), 2)          # t=0 and t=70

    def test_self_review_two_calls_per_response(self):
        w, a, _ = honey_pair()
        llm = FakeLLM()
        d6 = LLMSelfReview(llm=llm, model="m")
        run(d6.respond(a, SK["I8"], 1.0)); run(d6.respond(a, SK["R5"], 2.0))
        self.assertEqual(len(llm.log), 4)
        self.assertTrue(all("- S13 " not in c["user"] for c in llm.log))   # S13 is the planner's role

    def test_maintain_limited_to_card_plus_extra(self):
        w, a, _ = honey_pair()
        llm = FakeLLM(script=[{"skill": "S5", "maintain": ["physics", "timing", "cross_channel",
                                                            "cross_node", "consequence"], "reason": ""}])
        sid, keep = run(LLMSingle(llm=llm, model="m").respond(a, SK["I8"], 1.0))
        self.assertEqual(sid, "S5")
        self.assertEqual(len(keep - set(DS["S5"].invariants)), MAX_EXTRA)

    def test_llm_invalid_answer_falls_back(self):
        w, a, _ = honey_pair()
        d = LLMSingle(llm=FakeLLM(script=[{"skill": "S99", "maintain": []}, None]), model="m")
        self.assertEqual(run(d.respond(a, SK["I8"], 1.0)), (None, set()))
        self.assertEqual(run(d.respond(a, SK["I8"], 2.0)), (None, set()))
        self.assertEqual(d.stats["fallback"], 2)

    def test_verifier_counts_mission_mismatch(self):
        log = [{"t": 1, "node": "d1", "mission": "m1"}, {"t": 2, "node": "d2", "mission": "m1"},
               {"t": 3, "node": "d2", "mission": "m2"}, {"t": 4, "node": "d1", "mission": "m1"}]
        self.assertEqual(conflicts(log), 2)
        self.assertEqual(conflicts([]), 0)

    def test_registry_builds_every_defender(self):
        for name in ("def.none", "def.dummy", "def.random", "def.rule", "def.oracle", "def.concealed",
                     "def.fixed:S4"):
            self.assertTrue(hasattr(make(name, seed=0), "respond"), name)
        for name in ("def.llm_single", "def.llm_self_review", "def.swarm_pw"):
            self.assertTrue(hasattr(make(name, llm=FakeLLM(), model="m", seed=0), "respond"), name)
        self.assertTrue(hasattr(make("atk.scripted", seed=0), "planner"))


if __name__ == "__main__":
    unittest.main()
