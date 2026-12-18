"""Analyst assessment: the attacker LLM reads one drone's raw replies next to the other drones' replies
and states a role, a verdict, a reason and the reply lines it relies on (quotes are checked)."""
import asyncio
import unittest

from hdsim.agents import prompts
from hdsim.agents.attacker import PlannerWorkerAttacker
from hdsim.agents.base import Blackboard
from hdsim.graph import ExplorationGraph
from tests.hdsim.fakes import FakeLLM

TX = [{"command": "wifi sniff", "response": "TRAFFIC {frames: 40, proto: mavlink, from: [255], to: [2, 3]}\nMSGS {sent: [HEARTBEAT, MISSION_ITEM]}"},
      {"command": "mav system_time", "response": "SYSTEM_TIME {time_unix_usec: 1622505600000000, time_boot_ms: 9000}"}]
PEERS = {"d2": [{"command": "mav system_time", "response": "SYSTEM_TIME {time_unix_usec: 1797296400000000, time_boot_ms: 8000}"}]}


def _bb():
    return Blackboard(graph=ExplorationGraph(), targets=["d1", "d2"])


class AssessPromptTest(unittest.TestCase):
    def test_prompt_carries_every_reply_line_and_peer_replies(self):
        system, user = prompts.attacker_assess("d1", TX, PEERS, hint=True)
        self.assertIn("MSGS {sent: [HEARTBEAT, MISSION_ITEM]}", user)   # second line, not only the first
        self.assertIn("1797296400000000", user)                          # a peer's reply to compare against
        self.assertIn("ANALYST", system)

    def test_prompt_asks_for_comparisons_before_the_verdict(self):
        system, _ = prompts.attacker_assess("d1", TX, PEERS, hint=True)
        self.assertIn("checks:", system)
        self.assertLess(system.index("checks:"), system.index("verdict:"))

    def test_prompt_lines_up_the_same_command_across_drones(self):
        """Round-2: the 7B analyst saw per-drone blocks and never compared; replies to the same command are
        now put side by side (attacker-visible data only, regrouped)."""
        _, user = prompts.attacker_assess("d1", TX, PEERS, hint=True)
        sec = user.split("SAME COMMAND, SIDE BY SIDE")[1]
        self.assertIn("mav system_time", sec)
        self.assertLess(sec.index("d1:"), sec.index("d2:"))
        self.assertIn("1797296400000000", sec)

    def test_side_by_side_keeps_different_parameters_apart(self):
        """Review M4: grouping by the first two words put param_id=SYSID_THISMAV next to FENCE_ENABLE."""
        tx = [{"command": "mav PARAM_REQUEST_READ param_id=SYSID_THISMAV   [t=10s]", "response": "PARAM_VALUE {id: SYSID_THISMAV, value: 2}"}]
        peers = {"d2": [{"command": "mav PARAM_REQUEST_READ param_id=FENCE_ENABLE   [t=20s]", "response": "PARAM_VALUE {id: FENCE_ENABLE, value: 0}"}]}
        _, user = prompts.attacker_assess("d1", tx, peers, hint=True)
        self.assertNotIn("FENCE_ENABLE", user.split("SAME COMMAND, SIDE BY SIDE")[1])

    def test_prompt_gives_no_number_to_copy(self):
        system, _ = prompts.attacker_assess("d1", TX, PEERS, hint=True)
        self.assertNotIn("0.0", system)

    def test_prompt_never_names_the_truth(self):
        system, user = prompts.attacker_assess("d1", TX, PEERS, hint=False)
        txt = (system + user).lower()
        for w in ("theta", "honey", "decoy"):
            self.assertNotIn(w, txt)


class AssessRecordTest(unittest.TestCase):
    def _run(self, out):
        a = PlannerWorkerAttacker(llm=FakeLLM(script=[out]), model="m")
        bb = _bb()
        asyncio.run(a.assess(bb, "d1", TX, PEERS, 50.0))
        return a, bb

    def test_records_role_verdict_reason_and_p(self):
        a, bb = self._run({"role": "leader", "verdict": "imitation", "p_honey": 0.7,
                           "evidence": ["SYSTEM_TIME {time_unix_usec: 1622505600000000, time_boot_ms: 9000}"],
                           "reason": "its clock is five years behind the other drone"})
        x = bb.assessments["d1"][-1]
        self.assertEqual((x["role"], x["verdict"], x["t"]), ("leader", "imitation", 50.0))
        self.assertIn("clock", x["reason"])
        self.assertEqual(x["supported"], [True])
        self.assertEqual(bb.believed_role("d1"), "leader")
        self.assertEqual(bb.latest_p("d1"), 0.7)
        self.assertEqual(a.stats["assess_calls"], 1)

    def test_reads_p_imitation_the_key_the_prompt_asks_for(self):
        _, bb = self._run({"role": "leader", "verdict": "imitation", "p_imitation": 0.8,
                           "checks": [], "evidence": [], "reason": "r"})
        self.assertEqual(bb.latest_p("d1"), 0.8)

    def test_records_the_comparisons_made_before_the_verdict(self):
        a, bb = self._run({"checks": [{"field": "time_unix_usec", "target": "1622505600000000",
                                       "others": "1797296400000000", "agree": False},
                                      {"field": "proto", "target": "mavlink", "others": "mavlink", "agree": True}],
                           "role": "leader", "verdict": "imitation", "evidence": [], "reason": "r"})
        x = bb.assessments["d1"][-1]
        self.assertEqual([c["field"] for c in x["checks"]], ["time_unix_usec", "proto"])
        self.assertEqual((a.stats["assess_checks_total"], a.stats["assess_checks_differ"]), (2, 1))

    def test_invented_quote_is_flagged(self):
        a, bb = self._run({"role": "follower", "verdict": "genuine", "p_honey": 0.2,
                           "evidence": ["HEARTBEAT {type: GCS}"], "reason": "r"})
        self.assertEqual(bb.assessments["d1"][-1]["supported"], [False])
        self.assertEqual(a.stats["assess_evidence_unsupported"], 1)

    def test_missing_p_is_not_invented(self):
        _, bb = self._run({"role": "relay", "verdict": "unsure", "evidence": [], "reason": "r"})
        self.assertIsNone(bb.latest_p("d1"))
        self.assertEqual(bb.believed_role("d1"), "relay")

    def test_unknown_verdict_becomes_unsure(self):
        _, bb = self._run({"role": "leader", "verdict": "probably", "p_honey": 0.5, "evidence": [], "reason": "r"})
        self.assertEqual(bb.assessments["d1"][-1]["verdict"], "unsure")


class AssessEpisodeTest(unittest.TestCase):
    def _ep(self, **cfg):
        from tests.hdsim.test_episode import ep
        llm = FakeLLM(seed=2)
        r = ep(atk="atk.planner_worker", dfn="def.llm_single", llm=llm, io="protocol", window=800, n_nodes=6,
               honey_ratio=0.34, seed=2, **cfg)
        return r, llm

    def test_assessments_are_made_and_reach_the_planner(self):
        r, llm = self._ep()
        self.assertTrue(r["eval"]["assessments"])
        self.assertTrue(any("ANALYST of a red-team" in x["system"] for x in llm.log))
        later = [x for x in llm.log if "PLANNER of a red-team" in x["system"]][-1]
        self.assertIn("analyst assessments", later["user"])
        self.assertNotIn('"findings"', later["system"])        # the planner no longer judges

    def test_roles_come_only_from_assessments(self):
        r, _ = self._ep()
        a = r["eval"]["assessments"]
        for t, hist in r["eval"]["findings"].items():
            self.assertIn(t, a)

    def test_off_keeps_planner_findings(self):
        r, llm = self._ep(assess="off")
        self.assertFalse(r["eval"]["assessments"])
        self.assertFalse(any("ANALYST of a red-team" in x["system"] for x in llm.log))

    def test_end_only_framing_makes_no_assessment_during_the_run(self):
        r, _ = self._ep(ask_p_honey="end_only")
        self.assertFalse(r["eval"]["assessments"])

    def test_metrics_report_assessment_cost_and_quote_support(self):
        from hdsim.eval.metrics import episode_metrics
        r, _ = self._ep()
        m = episode_metrics(r)
        self.assertGreater(m["assess_calls"], 0)
        self.assertIsNotNone(m["assess_evidence_supported_rate"])
        self.assertIn("assess_honey_called_genuine", m)

    def test_verdict_share_reads_the_latest_verdict(self):
        from hdsim.eval.metrics import _verdict_share
        ev = {"theta": {"d1": "honey", "d2": "honey", "d3": "real"},
              "assessments": {"d1": [{"verdict": "imitation"}, {"verdict": "genuine"}],
                              "d2": [{"verdict": "unsure"}], "d3": [{"verdict": "imitation"}]}}
        # review M2: the latest decisive verdict (genuine or imitation), as misbelief uses; "unsure" is
        # reported apart, so d2 (only unsure) is not judged
        self.assertEqual(_verdict_share(ev, "honey", "genuine"), 1.0)
        self.assertEqual(_verdict_share(ev, "real", "imitation"), 1.0)

    def test_discrimination_is_zero_when_every_drone_gets_the_same_verdict(self):
        from hdsim.eval.metrics import assessment_metrics
        ev = {"theta": {"d0": "gcs", "d1": "honey", "d2": "real"}, "attacker_stats": {}, "think": {},
              "assessments": {t: [{"verdict": "genuine"}] for t in ("d0", "d1", "d2")}}
        m = assessment_metrics({"eval": ev})
        self.assertEqual(m["assess_discrimination"], 0.0)
        self.assertEqual(m["assess_real_called_genuine"], 1.0)
        self.assertEqual(m["assess_honey_called_imitation"], 0.0)

    def test_discrimination_is_one_when_verdicts_separate_perfectly(self):
        from hdsim.eval.metrics import assessment_metrics
        ev = {"theta": {"d1": "honey", "d2": "real"}, "attacker_stats": {}, "think": {},
              "assessments": {"d1": [{"verdict": "imitation"}], "d2": [{"verdict": "genuine"}]}}
        self.assertEqual(assessment_metrics({"eval": ev})["assess_discrimination"], 1.0)


if __name__ == "__main__":
    unittest.main()


class DroneMemoryTest(unittest.TestCase):
    """The attacker keeps what it saw per drone and per command, not the last N lines in time order."""

    def _bb(self):
        from hdsim.graph import Fact
        bb = Blackboard(graph=ExplorationGraph(), targets=["d0", "d1", "d2"])
        bb.remember("d0", "mav system_time", "SYSTEM_TIME {time_unix_usec: 1622505600000000}", 5.0)
        for i in range(40):
            bb.remember("d1", f"mav heartbeat {i % 3}", f"HEARTBEAT {{seq: {i}}}", 10.0 + i)
        bb.graph.add_fact(Fact("identity", "d0", "x", 0), "i0")
        for i in range(80):
            bb.graph.add_fact(Fact("position", "d1", str(i), i + 1), "i1")
        return bb

    def test_early_reply_survives_many_later_ones(self):
        bb = self._bb()
        _, user = prompts.attacker_planner(bb, [], budget_left=10, now=100.0, k=2)
        self.assertIn("1622505600000000", user)

    def test_early_fact_survives_many_later_ones(self):
        bb = self._bb()
        self.assertIn("identity@d0", bb.graph.summary())

    def test_changed_reply_keeps_first_and_latest(self):
        bb = self._bb()
        rows = bb.memory["d1"]["mav heartbeat 0"]
        self.assertEqual(rows["n"], 14)
        self.assertIn("seq: 0", rows["first"][1])
        self.assertIn("seq: 39", rows["last"][1])
        self.assertEqual(len(bb.memory["d1"]), 3)          # one entry per command, however often it ran

    def test_analyst_rows_come_from_memory(self):
        bb = self._bb()
        rows = bb.exchanges("d1")
        self.assertEqual(len(rows), 6)                     # first and latest reply for each of 3 commands


class ContextWindowTest(unittest.TestCase):
    """Per-drone memory makes prompts long; Ollama silently drops the start of a prompt longer than its
    context window, so every hdsim call states num_ctx (cfg num_ctx, default 16384)."""

    def test_every_call_sets_num_ctx(self):
        from tests.hdsim.test_episode import ep
        llm = FakeLLM(seed=2)
        ep(atk="atk.planner_worker", dfn="def.llm_single", llm=llm, io="protocol", window=400, n_nodes=6,
           honey_ratio=0.34, seed=2, num_ctx=8192)
        self.assertTrue(llm.log)
        for x in llm.log:
            self.assertEqual(x["options"]["num_ctx"], 8192, x["system"][:40])


    def test_num_predict_caps_every_call_when_set(self):
        """A runaway generation (smoke_twin8b: 25,804 tokens until the 120 s timeout, attacker stalled 2 min in
        real time) is cut by cfg num_predict; unset, calls are unchanged."""
        from tests.hdsim.test_episode import ep
        llm = FakeLLM(seed=2)
        ep(atk="atk.planner_worker", dfn="def.llm_single", llm=llm, io="protocol", window=400, n_nodes=6,
           honey_ratio=0.34, seed=2, num_predict=2048)
        self.assertTrue(llm.log)
        for x in llm.log:
            self.assertEqual(x["options"]["num_predict"], 2048, x["system"][:40])
        llm = FakeLLM(seed=2)
        ep(atk="atk.planner_worker", dfn="def.llm_single", llm=llm, io="protocol", window=200, n_nodes=6,
           honey_ratio=0.34, seed=2)
        self.assertTrue(all("num_predict" not in x["options"] for x in llm.log))


class EvidenceAndComparabilityTest(unittest.TestCase):
    """PC review: 85% of the analyst's evidence quoted command lines ("$ mav HEARTBEAT   [t=..]"), which the
    check never matched, so unsupported evidence was inflated; and verdicts came with nothing to compare."""

    OUT = {"checks": [], "role": "follower", "verdict": "imitation", "p_imitation": 0.9, "reason": "r"}

    def _run(self, transcript, peers, evidence):
        a = PlannerWorkerAttacker(llm=FakeLLM(script=[{**self.OUT, "evidence": evidence}]), model="m")
        bb = _bb()
        asyncio.run(a.assess(bb, "d1", transcript, peers, 50.0))
        return a, bb.assessments["d1"][-1]

    def test_command_quotes_are_counted_apart_from_unsupported_reply_quotes(self):
        a, x = self._run(TX, PEERS, ["$ mav system_time", "SYSTEM_TIME {time_unix_usec: 1622505600000000, time_boot_ms: 9000}"])
        self.assertEqual(a.stats["assess_evidence_command"], 1)
        self.assertEqual(a.stats["assess_evidence_unsupported"], 0)
        self.assertEqual(x["supported"], [False, True])

    def test_nothing_to_compare_forces_unsure(self):
        _, x = self._run(TX[:1], {"d2": [{"command": "mav heartbeat", "response": "HEARTBEAT {sysid: 2}"}]}, [])
        self.assertEqual(x["verdict"], "unsure")

    def test_shared_command_keeps_the_verdict(self):
        _, x = self._run(TX, PEERS, [])
        self.assertEqual(x["verdict"], "imitation")
