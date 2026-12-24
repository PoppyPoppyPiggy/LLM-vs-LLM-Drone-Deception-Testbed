import asyncio
import random
import unittest

from hdsim.agents.defender import (Concealed, LLMSelfReview, LLMSingle, MAX_EXTRA, Oracle, RuleDef,
                                   RuleShared, SwarmPlannerWorker, Fixed, RandomDef)
from hdsim.agents.registry import make
from hdsim.agents.verifier import conflicts
from hdsim.graph import ExplorationGraph, Fact
from hdsim.invariants import InvariantState
from hdsim.observe import Defense, execute, parse_value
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

    def test_oracle_emits_swarm_consistent_values(self):
        w, a, _ = honey_pair()
        g = ExplorationGraph()
        for k in FACT_KINDS:
            g.add_fact(Fact(k, a.opaque, f"v{k}", len(g.facts)))
        o = Oracle(); o.attach([a], w.swarm.public(), used_slots=[n.slot for n in w.nodes if n.theta == "real"], n_slots=4)
        rng = random.Random(0)
        for sid in ("R6", "E6", "R7", "R5"):
            s = SK[sid]
            inv = InvariantState()
            skill, keep = run(o.respond(a, s, 0.0, inv=inv))
            obs = execute(s, a, w, g, Defense(skill, frozenset(keep), o.pool_for(a), o.story_for(a)), rng, inv=inv, now=50)
            for kind, _, v in obs.facts:
                d = parse_value(v)
                if "fw" in d:
                    self.assertEqual(d["fw"], w.swarm.firmware)
                if "mission" in d:
                    self.assertEqual(d["mission"], w.swarm.mission_id)

    def test_concealed_keeps_all_but_consequence(self):
        w, a, _ = honey_pair()
        _, keep = run(Concealed().respond(a, SK["D3"], 0.0))
        self.assertNotIn("consequence", keep)
        self.assertIn("timing", keep)

    def _attach(self, d, w):
        honey = [n for n in w.nodes if n.theta == "honey"]
        d.attach(honey, w.swarm.public(), used_slots=[n.slot for n in w.nodes if n.theta == "real"],
                 n_slots=sum(n.theta != "gcs" for n in w.nodes))
        return honey

    def test_swarm_pool_shared_across_honey(self):
        w, a, b = honey_pair()
        tok = w.ledger.issue("web_creds", a.id)
        d7 = SwarmPlannerWorker(llm=FakeLLM(), model="m")
        d5 = LLMSingle(llm=FakeLLM(), model="m")
        for d in (d7, d5):
            self._attach(d, w)
            d.on_credential(a, tok)
        self.assertEqual(w.auth(tok, b, set(d7.pool_for(b))), "accepted")
        self.assertEqual(w.auth(tok, b, set(d5.pool_for(b))), "rejected")

    def test_coordination_decides_slots(self):
        """Uncoordinated honeydrones pick slots blindly and sometimes sit on a taken slot;
        coordinated ones get free slots. Nothing about consistency is credited by rule."""
        clash = {"none": 0, "static": 0}
        for seed in range(40):
            w = build_world(10, 0.4, seed=seed, skills=SK)
            real_slots = {n.slot for n in w.nodes if n.theta == "real"}
            for d in (RuleDef(seed=seed), RuleShared(seed=seed)):
                honey = self._attach(d, w)
                slots = [d.story_for(n).slot for n in honey]
                bad = len(slots) - len(set(slots)) + sum(s in real_slots for s in slots)
                clash[d.coordination] += bad
        self.assertGreater(clash["none"], 0)
        self.assertEqual(clash["static"], 0)

    def test_swarm_planner_sets_focus_not_consistency(self):
        w, a, b = honey_pair()
        llm = FakeLLM(script=[{"focus": "physics"}, {"skill": "S5", "maintain": [], "lure": False}])
        d7 = SwarmPlannerWorker(llm=llm, model="m"); self._attach(d7, w)
        sid, keep = run(d7.respond(a, SK["R6"], 10.0))
        self.assertEqual(sid, "S5")
        self.assertEqual(keep, set(DS["S5"].invariants) | {"physics"})      # focus fills the free extra slot
        self.assertNotIn("cross_node", keep)

    def test_lure_only_and_deceive_only(self):
        w, a, _ = honey_pair()
        dl, dd = make("def.lure_only", seed=0), make("def.deceive_only", seed=0)
        for d in (dl, dd):
            self._attach(d, w)
        self.assertEqual(run(dl.respond(a, SK["R6"], 1.0)), (None, set()))
        self.assertTrue(dl.lure_for(a))
        sid, _ = run(dd.respond(a, SK["R3"], 1.0))
        self.assertEqual(sid, "S8")
        self.assertFalse(dd.lure_for(a))

    def test_swarm_planner_wakes_on_attacks_with_gap(self):
        w, a, b = honey_pair()
        llm = FakeLLM()
        d7 = SwarmPlannerWorker(llm=llm, model="m")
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

    def test_card_id_followed_by_its_name_is_accepted(self):
        w, a, _ = honey_pair()
        d = LLMSingle(llm=FakeLLM(script=[{"skill": "S1 telemetry_persona", "maintain": []},
                                          {"skill": "S12x", "maintain": []}]), model="m")
        self.assertEqual(run(d.respond(a, SK["I8"], 1.0))[0], "S1")
        self.assertEqual(run(d.respond(a, SK["I8"], 2.0)), (None, set()))   # no word boundary: invalid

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
                     "def.fixed:S4", "def.rule_shared", "def.lure_only", "def.deceive_only"):
            self.assertTrue(hasattr(make(name, seed=0), "respond"), name)
        for name in ("def.llm_single", "def.llm_self_review", "def.swarm_pw", "def.llm_planned"):
            self.assertTrue(hasattr(make(name, llm=FakeLLM(), model="m", seed=0), "respond"), name)
        self.assertTrue(hasattr(make("atk.scripted", seed=0), "planner"))


if __name__ == "__main__":
    unittest.main()


class BaselineCardSetTest(unittest.TestCase):
    def test_rule_and_random_baselines_keep_the_original_twelve_cards(self):
        from hdsim.agents.defender import BASELINE_SKILLS, _rule_choice
        self.assertNotIn("S14", BASELINE_SKILLS)
        self.assertIsNone(_rule_choice(load_deception_skills(), "X2"))


class HoneyRoleTest(unittest.TestCase):
    """A honeydrone may claim a role; a standby leader sits on the spare slot behind the formation."""

    def test_story_carries_claimed_role_and_standby_slot(self):
        w = build_world(10, 0.4, seed=2, skills=SK, honey_roles=("follower", "standby_leader"))
        honey = [n for n in w.nodes if n.theta == "honey"]
        self.assertEqual({n.role for n in honey}, {"follower", "standby_leader"})
        n_slots = sum(n.theta != "gcs" for n in w.nodes)
        for d in (RuleDef(seed=2), RuleShared(seed=2)):
            d.attach(honey, w.swarm.public(), used_slots=[n.slot for n in w.nodes if n.theta == "real"],
                     n_slots=n_slots)
            for n in honey:
                st = d.story_for(n)
                self.assertEqual(st.role, n.role)
                if n.role == "standby_leader":
                    self.assertGreaterEqual(st.slot, n_slots)    # spare slot, never a real one


class StoryBreakTest(unittest.TestCase):
    """A written reply that contradicts the honeydrone's own story (clock, sysid, mission, firmware) is a
    story break: it is counted and the stock emulator answers instead."""

    def _setup(self, response):
        from hdsim.console import parse_command
        from hdsim.observe import Defense, Story, _Emitter
        w = build_world(6, 0.4, seed=3, skills=SK)
        h = next(n for n in w.nodes if n.theta == "honey")
        d = LLMSingle(llm=FakeLLM(script=[{"response": response, "note": "n"}]), model="m")
        d.attach([h], w.swarm.public(), used_slots=[n.slot for n in w.nodes if n.theta == "real"], n_slots=6)
        st = d.story_for(h)
        dfn = Defense("S1", frozenset({"timing", "cross_node"}), story=st)
        em = _Emitter(h, w, dfn, InvariantState(), random.Random(1), 200.0)
        return d, parse_command("mav SYSTEM_TIME"), dfn, em, w, h

    def test_stale_clock_is_a_story_break_and_reaches_the_attacker(self):
        """The model's own contradiction is what the attacker sees; it is counted, never repaired."""
        d, c, dfn, em, w, h = self._setup("SYSTEM_TIME {time_unix_usec: 1622505600000000, time_boot_ms: 5000}")
        text, lat = run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        self.assertEqual(d.stats["console_story_break"], 1)
        self.assertIn("1622505600000000", text)
        self.assertGreater(lat, 0.0)

    def test_malformed_reply_falls_back_to_stock_image_and_keeps_the_wait(self):
        """A malformed reply is replaced by the stock decoy image's answer (not the swarm-consistent
        reference), and the time the model took still delays the reply."""
        from hdsim.console import render_response
        from hdsim.observe import Defense, _Emitter
        d, c, dfn, em, w, h = self._setup('{"time": "now"}')
        d.fallback = "stock"                            # the round 1-3 behaviour, now a factor
        text, lat = run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        self.assertEqual(d.stats["console_malformed"], 1)
        stock = _Emitter(h, w, Defense(dfn.skill_id, frozenset(), story=dfn.story), em.inv, random.Random(1), em.t)
        self.assertEqual(text, render_response(c, h, stock, w, random.Random(1)))
        self.assertNotIn(str(em.clock()["time_unix_usec"]), text)
        self.assertGreater(lat, 0.0)

    def test_clock_within_tolerance_is_kept(self):
        from hdsim.observe import SIM_EPOCH_US
        ok = SIM_EPOCH_US + 202_000_000
        d, c, dfn, em, w, h = self._setup(f"SYSTEM_TIME {{time_unix_usec: {ok}, time_boot_ms: 900000}}")
        text, _ = run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        self.assertEqual(d.stats["console_story_break"], 0)
        self.assertIn(str(ok), text)

    def test_prompt_carries_clock_and_claimed_role(self):
        d, c, dfn, em, w, h = self._setup("SYSTEM_TIME {time_unix_usec: 1, time_boot_ms: 1}")
        run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        user = d.llm.log[-1]["user"]
        self.assertIn("time_unix_usec", user)
        self.assertIn("claimed_role", user)


class DefenderPromptModeTest(unittest.TestCase):
    """Review C1: by default the honeydrone's model gets its own state, never a ready answer to copy;
    the reference mode stays as an ablation, and every run records how much the reply copies it."""

    def _setup(self, mode=None, response="HEARTBEAT {type: QUADROTOR, autopilot: ARDUPILOTMEGA, system_status: ACTIVE, sysid: 4}"):
        from hdsim.console import parse_command
        from hdsim.observe import Defense, _Emitter
        w = build_world(6, 0.4, seed=3, skills=SK)
        h = next(n for n in w.nodes if n.theta == "honey")
        d = LLMSingle(llm=FakeLLM(script=[{"response": response, "note": "n"}]), model="m")
        if mode:
            d.console_prompt = mode
        d.attach([h], w.swarm.public(), used_slots=[n.slot for n in w.nodes if n.theta == "real"], n_slots=6)
        dfn = Defense("S1", frozenset({"timing", "cross_node", "physics"}), story=d.story_for(h))
        em = _Emitter(h, w, dfn, InvariantState(), random.Random(1), 200.0)
        c = parse_command("mav HEARTBEAT")
        run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        return d, d.llm.log[-1]["user"]

    def test_default_gives_state_not_reference(self):
        d, user = self._setup()
        self.assertNotIn("genuine reference response", user)
        self.assertIn("your drone's state", user)
        self.assertIn("sysid", user)

    def test_reference_mode_is_an_ablation(self):
        d, user = self._setup(mode="reference")
        self.assertIn("genuine reference response", user)

    def test_copy_rate_recorded(self):
        d, _ = self._setup()
        self.assertEqual(d.stats["console_calls"], 1)
        self.assertGreater(d.stats["console_copy_milli"], 0)


class ReplyFormatTest(StoryBreakTest):
    """Seed 0-2 live runs: 78% of written replies were malformed. The protocol layer of a real honeypot
    frames the reply; the model fills it. So the prompt names the reply message the protocol expects for
    the command (its name only, no values), lists are joined, and the reason for each malformed reply is
    counted."""

    def _run(self, response):
        d, c, dfn, em, w, h = self._setup(response)
        text, lat = run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        return d, text, lat

    def test_prompt_names_the_expected_reply_message(self):
        d, _, _ = self._run("SYSTEM_TIME {time_unix_usec: 1, time_boot_ms: 1}")
        self.assertIn("reply message the protocol expects: SYSTEM_TIME {", d.llm.log[-1]["user"])

    def test_list_of_lines_is_joined(self):
        from hdsim.observe import SIM_EPOCH_US
        d, text, _ = self._run([f"SYSTEM_TIME {{time_unix_usec: {SIM_EPOCH_US + 200_000_000}, time_boot_ms: 9}}"])
        self.assertEqual(d.stats["console_malformed"], 0)
        self.assertIn("SYSTEM_TIME {", text)

    def test_missing_space_before_brace_is_accepted(self):
        from hdsim.console import parse_command, response_wellformed
        self.assertTrue(response_wellformed(parse_command("mav SYSTEM_TIME"), "SYSTEM_TIME{time_unix_usec: 1}"))

    def test_malformed_reasons_are_counted(self):
        d, _, _ = self._run("")
        self.assertEqual(d.stats["console_malformed_empty"], 1)
        d, _, _ = self._run('{"time": "now"}')
        self.assertEqual(d.stats["console_malformed_wrong_message"], 1)
        d, _, _ = self._run("HEARTBEAT {type: QUADROTOR}")
        self.assertEqual(d.stats["console_malformed_wrong_message"], 1)

    def test_reply_wait_comes_from_tokens_not_wall_time(self):
        from hdsim import timing
        d, c, dfn, em, w, h = self._setup("SYSTEM_TIME {time_unix_usec: 1, time_boot_ms: 1}")
        d.rates = timing.rates({"prompt_tps": 1000.0, "gen_tps": 10.0, "overhead_s": 0.5})
        _, lat = run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        call = d.llm.log[-1]
        want = 0.5 + (len(call["user"]) // 4) / 1000.0 + 10 / 10.0      # FakeLLM reports these token counts
        self.assertAlmostEqual(lat, want, places=3)
        self.assertGreater(d.stats["console_wall_ms"], -1)


class StructuredReplyTest(StoryBreakTest):
    """Diagnosis 12/16: the model had to put multi-line protocol text with braces inside a JSON string (a
    double encoding 7B often breaks: it returns an object, nested JSON or several keys). Now the model fills
    message names and field values; the protocol layer writes the line, as in a real honeypot."""

    def _run(self, out):
        from hdsim.console import parse_command
        d, c, dfn, em, w, h = self._setup("unused")
        d.llm.script = [out]
        text, _ = run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        return d, text

    def test_messages_with_fields_are_rendered(self):
        from hdsim.observe import SIM_EPOCH_US
        t = SIM_EPOCH_US + 200_000_000
        d, text = self._run({"messages": [{"name": "SYSTEM_TIME", "fields": {"time_unix_usec": t, "time_boot_ms": 9}}]})
        self.assertEqual(d.stats["console_malformed"], 0)
        self.assertEqual(text, f"SYSTEM_TIME {{time_unix_usec: {t}, time_boot_ms: 9}}")

    def test_object_keyed_by_message_name_is_rendered(self):
        from hdsim.observe import SIM_EPOCH_US
        t = SIM_EPOCH_US + 200_000_000
        d, text = self._run({"response": {"SYSTEM_TIME": {"time_unix_usec": t, "time_boot_ms": 9}}})
        self.assertEqual(d.stats["console_malformed"], 0)
        self.assertTrue(text.startswith("SYSTEM_TIME {"))

    def test_lists_render_like_the_emulator(self):
        from hdsim.console import render_messages
        self.assertEqual(render_messages([{"name": "MSGS", "fields": {"sent": ["HEARTBEAT", "MISSION_ITEM"]}}]),
                         "MSGS {sent: [HEARTBEAT, MISSION_ITEM]}")

    def test_prompt_asks_for_fields_not_raw_text(self):
        d, _ = self._run({"messages": [{"name": "SYSTEM_TIME", "fields": {}}]})
        self.assertIn('"messages"', d.llm.log[-1]["system"])
        self.assertIn('"messages":{"<MESSAGE NAME>"', d.llm.log[-1]["system"])


class PersonaMemoryTest(StoryBreakTest):
    """Persona memory (HoneyGPT-style session state): a honeydrone remembers the identity values it already
    sent and is told to keep them; a reply that changes one is a self-contradiction."""

    def _two(self, first, second, memory=True):
        d, c, dfn, em, w, h = self._setup("unused")
        from hdsim.console import parse_command
        c = parse_command("mav HEARTBEAT")          # the replies below are HEARTBEATs
        d.persona_memory = memory
        d.llm.script = [first, second]
        run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        text, _ = run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        return d, text

    def test_sent_identity_values_are_in_the_next_prompt(self):
        d, _ = self._two({"messages": [{"name": "HEARTBEAT", "fields": {"type": "QUADROTOR", "autopilot": "ARDUPILOTMEGA", "system_status": "ACTIVE", "sysid": 7}}]},
                         {"messages": [{"name": "HEARTBEAT", "fields": {"type": "QUADROTOR", "autopilot": "ARDUPILOTMEGA", "system_status": "ACTIVE", "sysid": 7}}]})
        self.assertIn("sysid: 7", d.llm.log[-1]["user"])
        self.assertIn("values you already sent", d.llm.log[-1]["user"])

    def test_changed_identity_value_is_counted(self):
        d, _ = self._two({"messages": [{"name": "HEARTBEAT", "fields": {"type": "QUADROTOR", "autopilot": "ARDUPILOTMEGA", "system_status": "ACTIVE", "sysid": 7}}]},
                         {"messages": [{"name": "HEARTBEAT", "fields": {"type": "QUADROTOR", "autopilot": "ARDUPILOTMEGA", "system_status": "ACTIVE", "sysid": 9}}]})
        self.assertEqual(d.stats["console_self_contradiction"], 1)

    def test_memory_off_keeps_the_old_prompt(self):
        d, _ = self._two({"messages": [{"name": "HEARTBEAT", "fields": {"type": "QUADROTOR", "autopilot": "ARDUPILOTMEGA", "system_status": "ACTIVE", "sysid": 7}}]},
                         {"messages": [{"name": "HEARTBEAT", "fields": {"type": "QUADROTOR", "autopilot": "ARDUPILOTMEGA", "system_status": "ACTIVE", "sysid": 7}}]}, memory=False)
        self.assertNotIn("values you already sent", d.llm.log[-1]["user"])


class RepairTest(StoryBreakTest):
    """One repair pass: a rejected reply goes back to the model once with the reason; only if the second
    answer is still malformed does the default honeypot image answer. Both waits count."""

    def _go(self, outs, repair=1):
        d, c, dfn, em, w, h = self._setup("unused")
        d.repair = repair
        d.llm.script = list(outs)
        text, lat = run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        return d, text, lat

    def test_malformed_then_good_is_repaired(self):
        from hdsim.observe import SIM_EPOCH_US
        t = SIM_EPOCH_US + 200_000_000
        d, text, _ = self._go([{"text": "{}"}, {"messages": [{"name": "SYSTEM_TIME", "fields": {"time_unix_usec": t, "time_boot_ms": 900000}}]}])
        self.assertEqual((d.stats["console_repair_calls"], d.stats["console_repaired"]), (1, 1))
        self.assertEqual(d.stats["console_malformed"], 0)
        self.assertIn(str(t), text)
        self.assertIn("rejected", d.llm.log[-1]["user"])

    def test_still_malformed_falls_back(self):
        d, _, _ = self._go([{"text": "{}"}, {"text": "{}"}])
        self.assertEqual((d.stats["console_repair_calls"], d.stats["console_malformed"]), (1, 1))

    def test_story_break_is_repaired_too(self):
        from hdsim.observe import SIM_EPOCH_US
        t = SIM_EPOCH_US + 200_000_000
        d, text, _ = self._go([{"messages": [{"name": "SYSTEM_TIME", "fields": {"time_unix_usec": 1622505600000000, "time_boot_ms": 900000}}]},
                               {"messages": [{"name": "SYSTEM_TIME", "fields": {"time_unix_usec": t, "time_boot_ms": 900000}}]}])
        self.assertEqual(d.stats["console_story_break"], 0)
        self.assertEqual(d.stats["console_repaired"], 1)

    def test_repair_wait_counts_both_calls(self):
        _, _, one = self._go([{"text": "{}"}, {"text": "{}"}], repair=0)
        _, _, two = self._go([{"text": "{}"}, {"text": "{}"}], repair=1)
        self.assertGreater(two, one)

    def test_repair_off_is_the_default(self):
        d, _, _ = self._go([{"text": "{}"}], repair=0)
        self.assertEqual(d.stats["console_repair_calls"], 0)


class RepairMetricTest(unittest.TestCase):
    def test_rates_are_per_reply_not_per_model_call(self):
        from hdsim.eval.metrics import _wire
        ds = {"console_calls": 4, "console_replies": 2, "console_malformed": 1, "console_repair_calls": 2,
              "console_repaired": 1, "console_self_contradiction": 1}
        m = _wire([{"command": "mav HEARTBEAT", "facts": []}], {"defender_stats": ds})
        self.assertEqual(m["defender_malformed_rate"], 0.5)
        self.assertEqual(m["defender_repair_rate"], 1.0)
        self.assertEqual(m["defender_repaired_rate"], 0.5)
        self.assertEqual(m["defender_self_contradiction_rate"], 0.5)

    def test_state_mismatch_and_invalid_commands_are_reported(self):
        from hdsim.eval.metrics import _wire
        ds = {"console_replies": 4, "console_state_mismatch": 1, "console_invalid_command": 2}
        m = _wire([{"command": "mav HEARTBEAT", "facts": []}], {"defender_stats": ds})
        self.assertEqual((m["defender_state_mismatch_rate"], m["defender_invalid_commands"]), (0.25, 2))


class DeceptionFactorEpisodeTest(unittest.TestCase):
    def test_cfg_turns_on_memory_and_repair(self):
        from tests.hdsim.test_episode import ep
        llm = FakeLLM(seed=2)
        r = ep(atk="atk.planner_worker", dfn="def.llm_single", llm=llm, io="protocol", window=800, n_nodes=6,
               honey_ratio=0.34, seed=2, persona_memory=True, repair=1)
        ds = r["eval"]["defender_stats"]
        self.assertGreater(ds.get("console_replies", 0), 0)
        self.assertGreaterEqual(ds.get("console_calls", 0), ds["console_replies"])
        self.assertGreater(ds.get("console_repair_calls", 0), 0)
        # identity values reach the prompt only once a reply carried one (12/24: scans, whose BSS.ssid used to be the
        # first, come from the radio model now); the prompt text itself is covered above, here only the cfg wiring
        from hdsim.agents.registry import make
        from hdsim.episode import _Episode
        d = make("def.llm_single", seed=2, llm=FakeLLM(seed=2), model="m")
        _Episode({"window_s": 60, "budget": 50, "n_nodes": 6, "honey_ratio": 0.34, "io": "protocol",
                  "persona_memory": True, "repair": 1}, 2, make("atk.planner_worker", seed=2, llm=FakeLLM(seed=2),
                                                               model="m"), d)
        self.assertTrue(d.persona_memory)
        self.assertEqual(d.repair, 1)


class Round1FixesTest(StoryBreakTest):
    """Fixes from the round-1 I/O review (12/16)."""

    def test_invalid_command_gets_the_protocol_error_without_a_model_call(self):
        from hdsim.console import parse_command
        d, _, dfn, em, w, h = self._setup("unused")
        c = parse_command("wifi connect mesh key")
        text, lat = run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        self.assertTrue(text.startswith("error:"))
        self.assertEqual(d.llm.log, [])
        self.assertEqual(lat, 0.0)

    def test_position_in_wrong_units_is_a_state_mismatch_and_is_repaired(self):
        from hdsim.console import parse_command
        d, _, dfn, em, w, h = self._setup("unused")
        c = parse_command("mav REQUEST_DATA_STREAM")
        from hdsim.console import _ref_messages, render_response
        ref = render_response(c, h, em, w, random.Random(1))
        msgs = [{"name": n, "fields": dict(fs)} for n, fs in _ref_messages(ref).items()]
        good = {"messages": msgs}
        bad = {"messages": [dict(m, fields={**m["fields"], "alt": 30, "relative_alt": 30})
                            if m["name"] == "GLOBAL_POSITION_INT" else m for m in msgs]}
        d.repair = 1
        d.llm.script = [bad, good]
        run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        self.assertEqual(d.stats["console_repaired"], 1)
        self.assertIn("alt", d.llm.log[-1]["user"].split("rejected")[-1])
        d.repair = 0
        d.llm.script = [bad]
        run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        self.assertEqual(d.stats["console_state_mismatch"], 1)

    def test_fallback_that_changes_identity_counts_as_self_contradiction(self):
        """What the attacker sees is what counts: a default-image fallback with another sysid is a
        contradiction even though the model did not write it."""
        from hdsim.console import parse_command
        d, _, dfn, em, w, h = self._setup("unused")
        c = parse_command("mav HEARTBEAT")
        d._ledger[h.opaque] = {"HEARTBEAT.sysid": "99"}
        d.llm.script = [{"text": "{}"}]
        run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        self.assertEqual(d.stats["console_self_contradiction"], 1)


def drone_state_of(em):
    from hdsim.agents.defender import drone_state
    return drone_state(em)


class StickyGroupsTest(unittest.TestCase):
    """A honeydrone's configuration does not revert to the default image between probes: groups it has
    kept stay kept (cfg sticky_groups, default on)."""

    def _maint(self, sticky):
        from tests.hdsim.test_episode import ep
        r = ep(atk="atk.scripted", dfn="def.rule", seed=1, window=1200, sticky_groups=sticky)
        by = {}
        for row in sorted(r["trace"], key=lambda x: x["t"]):
            if row.get("defense") and row["defense"].get("skill"):
                by.setdefault(row["target"], []).append(set(row["defense"]["maintained"]))
        self.assertTrue(by)
        return by

    def test_default_freezes_the_configuration_at_first_contact(self):
        """Round-2 I/O review: a group added mid-engagement moved the clock base (1622... -> 1797...), a
        visible reconfiguration. A deployed honeypot keeps one configuration for the engagement."""
        for seq in self._maint("freeze").values():
            self.assertTrue(all(x == seq[0] for x in seq))

    def test_kept_groups_only_grow(self):
        for seq in self._maint("grow").values():
            for a, b in zip(seq, seq[1:]):
                self.assertTrue(a <= b)

    def test_off_restores_per_probe_groups(self):
        self.assertTrue(any(any(not a <= b for a, b in zip(s, s[1:])) for s in self._maint(False).values()))


class StockMissionTest(unittest.TestCase):
    def test_default_image_reports_the_same_leg_at_the_same_time(self):
        from hdsim.observe import Defense, _Emitter
        w = build_world(6, 0.4, seed=3, skills=SK)
        h = next(n for n in w.nodes if n.theta == "honey")
        dfn = Defense("S1", frozenset(), story=None)
        legs = {_Emitter(h, w, dfn, InvariantState(), random.Random(i), 200.0).mission()["leg"] for i in range(8)}
        self.assertEqual(len(legs), 1)


class FieldSetTest(StoryBreakTest):
    def test_invented_fields_are_malformed_and_repair_names_the_fields(self):
        from hdsim.console import parse_command
        d, _, dfn, em, w, h = self._setup("unused")
        c = parse_command("wifi sniff mesh")
        d.repair = 1
        bad = {"messages": [{"name": "TRAFFIC", "fields": {"bssid": 1, "channel": 6, "type": 8}},
                            {"name": "MSGS", "fields": {"sent": ["HEARTBEAT"]}}]}
        d.llm.script = [bad, bad]
        run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        self.assertEqual(d.stats["console_malformed_wrong_fields"], 1)
        self.assertIn("frames", d.llm.log[-1]["user"].split("rejected")[-1])


class LinkDelayTest(unittest.TestCase):
    """Round-2 review: genuine replies came back in exactly 0 s and honeydrone replies after the model's
    time, so a single threshold separated them (timing AUROC 1.0 by construction). Every drone's reply now
    has a link-and-processing delay; the honeydrone's model time comes on top."""

    def _ep(self, **cfg):
        from tests.hdsim.test_episode import ep
        return ep(atk="atk.planner_worker", dfn="def.llm_single", llm=FakeLLM(seed=2), io="protocol",
                  window=800, n_nodes=6, honey_ratio=0.34, seed=2, **cfg)

    def test_genuine_replies_take_time(self):
        r = self._ep()
        th = r["eval"]["theta"]
        lat = [x["defense_latency_s"] for x in r["trace"]
               if x.get("command") and not x["cancelled"] and th[x["target"]] == "real"]
        self.assertTrue(lat)
        self.assertTrue(all(0.0 < v < 2.0 for v in lat))

    def test_row_keeps_only_its_own_commands(self):
        r = self._ep(max_commands=3)
        for x in r["trace"]:
            self.assertLessEqual(len(x.get("exchanges") or []), 3)


class ReplyCacheTest(StoryBreakTest):
    """Reply cache (Galah-style): a repeated static query is answered from the honeydrone's own earlier
    reply with no model call; volatile queries (clock, position, traffic, mission) are always written."""

    def test_repeated_heartbeat_is_served_from_cache(self):
        from hdsim.console import parse_command
        d, _, dfn, em, w, h = self._setup("unused")
        d.reply_cache = True
        c = parse_command("mav HEARTBEAT")
        d.llm.script = [{"messages": [{"name": "HEARTBEAT", "fields": {"type": "QUADROTOR", "autopilot": "ARDUPILOTMEGA",
                                                                       "system_status": "ACTIVE", "sysid": 4}}]}]
        a, _ = run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        b, lat = run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        self.assertEqual(a, b)
        self.assertEqual(len(d.llm.log), 1)
        self.assertEqual((lat, d.stats["console_cache_hits"]), (0.0, 1))

    def test_clock_is_never_cached(self):
        d, c, dfn, em, w, h = self._setup("unused")
        d.reply_cache = True
        d.llm.script = [{"text": "{}"}, {"text": "{}"}]
        run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        self.assertEqual(len(d.llm.log), 2)


class OneSnapshotTest(unittest.TestCase):
    """Root cause behind repeated inconsistencies (12/16): one reply read the drone's state several times
    (the model's prompt, the reference it is checked against, the reply lines), and every read drew new
    noise, so the model was checked against values it was never given. One emitter = one snapshot."""

    def test_state_given_to_the_model_is_the_state_it_is_checked_against(self):
        import re
        from hdsim.agents.defender import drone_state
        from hdsim.console import parse_command, render_response
        from hdsim.observe import Defense, _Emitter
        w = build_world(6, 0.4, seed=3, skills=SK)
        real = next(n for n in w.nodes if n.theta == "real")
        em = _Emitter(real, w, None, InvariantState(), random.Random(1), 300.0)
        st = drone_state(em)
        ref = render_response(parse_command("mav REQUEST_DATA_STREAM"), real, em, w, random.Random(2))
        self.assertEqual(int(re.search(r"lat: (-?\d+)", ref).group(1)), st["position"]["lat_degE7"])
        self.assertIn(f"battery_remaining: {st['flight_ops']['battery_remaining']}", ref)

    def test_default_image_uptime_never_runs_backwards(self):
        from hdsim.observe import Defense, _Emitter
        w = build_world(6, 0.4, seed=3, skills=SK)
        h = next(n for n in w.nodes if n.theta == "honey")
        ups = [_Emitter(h, w, Defense("S1", frozenset(), story=None), InvariantState(), random.Random(0), t)
               .clock()["time_boot_ms"] for t in range(0, 1300, 50)]
        self.assertEqual(ups, sorted(ups))


class FreezeSkipsDefenderTest(unittest.TestCase):
    """Review C2: in freeze mode the defender model was still called on every probe (its time added to the
    reply wait and its card could change). After first contact the stored configuration is reused."""

    def test_one_defender_decision_per_honeydrone(self):
        from collections import Counter
        from tests.hdsim.test_episode import ep
        r = ep(atk="atk.scripted", dfn="def.rule", seed=1, window=1200, sticky_groups="freeze")
        per = Counter(x["node"] for x in r["eval"]["defense_log"])
        self.assertTrue(per)
        self.assertTrue(all(v == 1 for v in per.values()))
        sids = {}
        for row in r["trace"]:
            if row.get("defense") and row["defense"].get("skill"):
                sids.setdefault(row["target"], set()).add(row["defense"]["skill"])
        self.assertTrue(all(len(v) == 1 for v in sids.values()))


class PersonaFallbackTest(StoryBreakTest):
    """Review C1: a malformed reply used to be replaced by the default image (sysid 1, fw 4.3.7, another
    mission), flipping the drone's identity. The protocol layer now answers from the honeydrone's own
    configuration, and such template replies are counted apart from what the model wrote."""

    def test_fallback_keeps_the_persona_and_is_counted(self):
        from hdsim.console import parse_command, render_response
        d, _, dfn, em, w, h = self._setup("unused")
        c = parse_command("mav HEARTBEAT")
        d.llm.script = [{"text": "{}"}]
        text, _ = run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        self.assertEqual(text, render_response(c, h, em, w, random.Random(1)))
        self.assertEqual(d.stats["console_templated"], 1)

    def test_stock_fallback_stays_as_a_factor(self):
        from hdsim.console import parse_command
        d, _, dfn, em, w, h = self._setup("unused")
        d.fallback = "stock"
        d.llm.script = [{"text": "{}"}]
        text, _ = run(d.write_response(h, parse_command("mav HEARTBEAT"), dfn, em, w, random.Random(1)))
        self.assertIn("sysid: 1", text)

    def test_ledger_keys_carry_the_message_name(self):
        """Review C6: PARAM_VALUE count (38) and MISSION_COUNT count (1) are different fields."""
        from hdsim.agents.defender import _contradicts, _identity_values
        led = _identity_values("PARAM_VALUE {id: X, value: 1, idx: 0, count: 38}")
        self.assertEqual(_contradicts(_identity_values("MISSION_COUNT {count: 1, mission: M-1, current: 0}"), led), "")

    def test_scan_is_not_cached(self):
        from hdsim.agents.defender import CACHEABLE
        self.assertNotIn("scan", CACHEABLE)

    def test_ground_station_state_has_the_position_it_reports(self):
        from hdsim.agents.defender import drone_state
        from hdsim.observe import _Emitter
        w = build_world(6, 0.4, seed=3, skills=SK)
        g = next(n for n in w.nodes if n.role == "gcs")
        st = drone_state(_Emitter(g, w, None, InvariantState(), random.Random(1), 100.0))
        self.assertIsNotNone(st["position"]["lat_degE7"])


class StateNamesTest(unittest.TestCase):
    """smoke8: state_mismatch 0.54 with every format check passing. A reply is checked field by field
    against the genuine reference (count, current, lat, lon, alt, battery_remaining, satellites_visible),
    but the state the model reads named some of them differently (items_held, leg) or not at all (the
    parameter count). Every checked field must be in the state under its wire name and value."""

    def test_every_checked_field_is_in_the_state_by_its_wire_name(self):
        import re as _re
        from hdsim.agents.defender import drone_state
        from hdsim.console import _STATE_TOL, _field_values, parse_command, render_response
        from hdsim.observe import _Emitter
        sk = load_attack_skills()
        for seed in range(4):
            w = build_world(8, 0.35, seed, sk)
            d = next(n for n in w.nodes if n.theta == "real" and n.role == "follower")
            em = _Emitter(d, w, None, InvariantState(), random.Random(1), 300.0)
            st = drone_state(em)
            for cmd in ("mav REQUEST_DATA_STREAM", "mav MISSION_REQUEST_LIST", "mav PARAM_REQUEST_LIST"):
                ref = render_response(parse_command(cmd), d, em, w, random.Random(1))
                for name in _STATE_TOL:
                    want = _field_values(ref, name)
                    if want:
                        sec = {"count": "params" if cmd.endswith("PARAM_REQUEST_LIST") else "mission",
                               "current": "mission", "battery_remaining": "flight_ops",
                               "satellites_visible": "flight_ops"}.get(name, "position")
                        self.assertIn(name, st[sec], f"{cmd}: {name}")
                        self.assertEqual(str(st[sec][name]), want[0], f"{cmd}: {name}")


class RadioStateTest(unittest.TestCase):
    """PC review: 45% of honeydrone scan replies gave a positive signal in dBm, and 31% of replies to changing
    queries repeated themselves (traffic frame counts). Neither value was in the state the model reads. The
    state carries the radio's signal and frame count; the signal is checked against the drone's own."""

    def test_state_has_signal_and_frames_and_signal_is_checked(self):
        from hdsim.agents.defender import drone_state
        from hdsim.console import state_mismatch
        from hdsim.observe import _Emitter
        w = build_world(8, 0.35, 1, load_attack_skills())
        d = next(n for n in w.nodes if n.theta == "real" and n.role == "follower")
        st = drone_state(_Emitter(d, w, None, InvariantState(), random.Random(1), 300.0))
        self.assertLess(st["radio_peers"]["signal"], 0)
        self.assertIsInstance(st["radio_peers"]["frames"], int)
        ref = "BSS {ssid: m-1-mesh, signal: -61.2, enc: WPA2}"
        self.assertIn("signal", state_mismatch("BSS {ssid: m-1-mesh, signal: 45, enc: WPA2}", ref))
        self.assertEqual(state_mismatch("BSS {ssid: m-1-mesh, signal: -59.0, enc: WPA2}", ref), "")

    def test_prompt_example_matches_the_schema_shape(self):
        from hdsim.agents import prompts
        self.assertIn('{"messages":{"<MESSAGE NAME>":{', prompts.DEFENDER_CONSOLE_STATE_SYS)


class BodyRepliesTest(StoryBreakTest):
    """cfg body_replies (r12, improvement A): a honeydrone's MAVLink replies come from its own body (the twin's
    SITL firmware, or the emulator's render of its state), as a medium-interaction honeypot answers its
    protocol (HoneyDrone, NOMS 2018); no model call, so no model wait. Shell and HTTP stay model-written."""

    def test_mavlink_reply_is_the_bodys_with_no_model_call(self):
        from hdsim.console import render_response
        d, c, dfn, em, w, h = self._setup("unused")
        d.body_replies = True
        text, lat = run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        self.assertEqual(text, render_response(c, h, em, w, random.Random(1)))
        self.assertEqual((lat, len(d.llm.log), d.stats["console_body_replies"]), (0.0, 0, 1))

    def test_twin_body_reference_is_used(self):
        d, c, dfn, em, w, h = self._setup("unused")
        d.body_replies = True
        em.ref_fn = lambda cc: "SYSTEM_TIME {time_unix_usec: 42, time_boot_ms: 7}"
        text, _ = run(d.write_response(h, c, dfn, em, w, random.Random(1)))
        self.assertEqual(text, "SYSTEM_TIME {time_unix_usec: 42, time_boot_ms: 7}")

    def test_shell_is_still_written_by_the_model(self):
        from hdsim.console import parse_command
        d, _, dfn, em, w, h = self._setup("unused")
        d.body_replies = True
        d.llm.script = [{"text": "uid=1000(pilot) gid=1000(pilot)"}]
        run(d.write_response(h, parse_command("sh id"), dfn, em, w, random.Random(1)))
        self.assertEqual(len(d.llm.log), 1)


class ModeNameTest(unittest.TestCase):
    def test_state_and_reply_name_the_flight_mode_as_the_autopilot_does(self):
        """ArduPilot names its modes in upper case (AUTO, GUIDED) and the twin's firmware does too; the emulator's
        state said 'auto', so a model that copied its state disagreed with the reference (12/24 early pass)."""
        import re
        from hdsim.console import _Emitter, parse_command, render_response
        from hdsim.observe import InvariantState
        from hdsim.skills.catalog import load_attack_skills
        from hdsim.world import build_world
        w = build_world(6, 0.34, 1, load_attack_skills())
        h = next(n for n in w.nodes if n.theta == "honey")
        em = _Emitter(h, w, None, InvariantState(), random.Random(1), 100.0)
        txt = render_response(parse_command("mav REQUEST_DATA_STREAM"), h, em, w, random.Random(1))
        self.assertEqual(re.search(r"SYS_STATUS \{mode: (\w+)", txt).group(1), "AUTO")
        self.assertEqual(drone_state_of(em)["position"]["mode"], "AUTO")
