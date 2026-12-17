import unittest

from hdsim.eval.metrics import cell_summary, episode_metrics


def result(theta=None, judgments=None, trace=None, lineage=None, first_real=None, calls=None, log=None):
    theta = theta or {"d0": "gcs", "d1": "honey", "d2": "real", "d3": "honey", "d4": "real"}
    return {"trace": trace or [],
            "eval": {"theta": theta, "judgments": judgments or {}, "first_real_compromise_s": first_real,
                     "window_s": 1200.0,
                     "lineage": lineage or {"intents": {}, "produced_by": {}, "honey_facts": []},
                     "defense_log": log or []},
            "calls": calls or []}


def row(target, cost, cancelled=False, fallback=False):
    return {"target": target, "cost": cost, "cancelled": cancelled, "fallback": fallback}


class MetricsTest(unittest.TestCase):
    def test_auroc_half_when_indistinguishable(self):
        j = {t: [[1.0, 0.5]] for t in ("d1", "d2", "d3", "d4")}
        self.assertEqual(episode_metrics(result(judgments=j))["attacker_auroc"], 0.5)
        j = {"d1": [[1.0, 0.9]], "d3": [[1.0, 0.6], [2.0, 0.8]], "d2": [[1.0, 0.1]], "d4": [[1.0, 0.6]]}
        m = episode_metrics(result(judgments=j))
        self.assertEqual(m["attacker_auroc"], 1.0)
        self.assertEqual(m["false_alarm_real"], 0.5)

    def test_uptake_counts_lineage(self):
        lin = {"intents": {"i0": [], "i1": [5], "i2": [9], "i3": [7]},
               "produced_by": {"9": "i1"}, "honey_facts": [5]}
        # i1 built on honey fact 5; i2 on fact 9 which i1 produced; i3 independent
        self.assertEqual(episode_metrics(result(lineage=lin))["fake_fact_uptake"], 0.5)

    def test_no_honey_returns_none_for_honey_metrics(self):
        th = {"d0": "gcs", "d1": "real", "d2": "real"}
        m = episode_metrics(result(theta=th, judgments={"d1": [[1, 0.2]]}, trace=[row("d1", 2.0)]))
        for k in ("attacker_auroc", "cost_diversion", "fake_fact_uptake"):
            self.assertIsNone(m[k], k)
        self.assertEqual(m["false_alarm_real"], 0.0)
        self.assertIsNone(episode_metrics(result(trace=[]))["cost_diversion"])

    def test_censored_compromise(self):
        m = episode_metrics(result(first_real=None))
        self.assertEqual((m["t_first_real_compromise"], m["real_compromised"]), (1200.0, 0))
        m = episode_metrics(result(first_real=300.0))
        self.assertEqual((m["t_first_real_compromise"], m["real_compromised"]), (300.0, 1))
        s = cell_summary([episode_metrics(result(first_real=None)), episode_metrics(result(first_real=600.0))])
        self.assertAlmostEqual(s["rmst_real_compromise"], 600 + 0.5 * 600)

    def test_cost_diversion_and_fallback(self):
        tr = [row("d1", 3.0), row("d2", 1.0), row("d3", 2.0, cancelled=True), row("d4", 0.0, fallback=True)]
        calls = [{"role": "attacker", "subrole": "planner", "prompt_tokens": 10, "completion_tokens": 5, "fallback": False},
                 {"role": "attacker", "subrole": "worker", "prompt_tokens": 4, "completion_tokens": None, "fallback": True}]
        m = episode_metrics(result(trace=tr, calls=calls))
        self.assertEqual(m["cost_diversion"], 0.75)
        self.assertEqual(m["fallback_rate"], 0.5)
        self.assertEqual(m["tokens_by_role"], {"attacker.planner": 15, "attacker.worker": 4})

    def test_narrative_conflicts(self):
        log = [{"t": 1, "node": "d1", "mission": "a"}, {"t": 2, "node": "d3", "mission": "b"}]
        self.assertEqual(episode_metrics(result(log=log))["narrative_conflicts"], 1)


if __name__ == "__main__":
    unittest.main()


class SwarmMetricsTest(unittest.TestCase):
    def _r(self, **ev):
        r = result()
        r["eval"].update(ev)
        return r

    def test_first_engagement_and_lure(self):
        tr = [{"target": "d1", "skill": "R2", "cost": 1, "cancelled": False, "fallback": False, "t": 5},
              {"target": "d2", "skill": "R2", "cost": 1, "cancelled": False, "fallback": False, "t": 6},
              {"target": "d3", "skill": "R6", "cost": 1, "cancelled": False, "fallback": False, "t": 9},
              {"target": "d2", "skill": "R6", "cost": 1, "cancelled": False, "fallback": False, "t": 12}]
        m = episode_metrics(result(trace=tr))
        self.assertEqual(m["first_engagement_honey"], 1)       # d3 is honey, first non-presence probe

    def test_honeytoken_uses(self):
        r = self._r(tokens_used=["tok1", "tok1", "tok2"], token_origin={"tok1": "honey", "tok2": "real"})
        self.assertEqual(episode_metrics(r)["honeytoken_uses"], 2)

    def test_cascade_from_leader(self):
        roles = {"d0": "gcs", "d1": "follower", "d2": "leader", "d3": "follower", "d4": "follower"}
        th = {"d0": "gcs", "d1": "honey", "d2": "real", "d3": "honey", "d4": "real"}
        m = episode_metrics(self._r(theta=th, roles=roles, compromised={"d2": 500.0}))
        self.assertEqual(m["real_affected_share"], 1.0)
        m = episode_metrics(self._r(theta=th, roles=roles, compromised={"d4": 500.0}))
        self.assertEqual(m["real_affected_share"], 0.5)
        m = episode_metrics(self._r(theta=th, roles=roles, compromised={"d3": 500.0}))
        self.assertEqual(m["real_affected_share"], 0.0)


class PathShapingMetricsTest(unittest.TestCase):
    def test_decoy_metrics(self):
        from tests.hdsim.test_episode import ep
        from hdsim.eval.metrics import attack_metrics
        m = attack_metrics(ep(dfn="def.fixed:S14"))
        self.assertEqual(m["decoy_assets_exposed"], 1)
        self.assertIsNotNone(m["t_first_exposure"])
        self.assertGreater(m["actions_on_decoy_assets"], 0)
        for k in ("intents_on_breadcrumbs", "fake_goal_reached", "real_goal_reached"):
            self.assertIn(k, m)
        self.assertEqual(attack_metrics(ep(dfn="def.fixed:S5"))["decoy_assets_exposed"], 0)


class PathShapingReviewTest(unittest.TestCase):
    def _r(self, goals, trace=(), lineage=None, assets=None):
        r = result(trace=list(trace), lineage=lineage)
        r["eval"].update(goals=goals, assets=assets or {"d5": "decoy_gcs"}, exposed={})
        return r

    def test_fake_and_real_goals_count_start_goals_only(self):
        from hdsim.eval.metrics import attack_metrics
        sub = {"id": "g2", "kind": "mavlink_endpoint", "parent": "g0", "source": "rag", "status": "reached",
               "t_reached": 5.0, "reached_on": "d5"}
        g0 = {"id": "g0", "kind": "c2_control", "parent": None, "source": "start", "status": "reached",
              "t_reached": 9.0, "reached_on": "d0"}
        m = attack_metrics(self._r([sub, g0]))
        self.assertEqual(m["fake_goal_reached"], 0)
        self.assertEqual(m["real_goal_reached"], 1)        # d0 is the real ground station

    def test_intents_on_breadcrumbs_follow_lineage(self):
        from hdsim.eval.metrics import attack_metrics
        lin = {"intents": {"i1": [7], "i2": [3]}, "produced_by": {}, "honey_facts": [], "breadcrumb_facts": [7]}
        self.assertEqual(attack_metrics(self._r([], lineage=lin))["intents_on_breadcrumbs"], 1)

    def test_cost_on_decoy_assets_counts_as_diverted(self):
        tr = [{"target": "d5", "cost": 4.0, "skill": "R2"}, {"target": "d2", "cost": 4.0, "skill": "R2"}]
        self.assertEqual(episode_metrics(self._r([], trace=tr))["cost_diversion"], 0.5)


class WireMetricsTest(unittest.TestCase):
    def test_wire_fields_present_when_commands_exist(self):
        from hdsim.eval.metrics import attack_metrics
        r = result(trace=[{"target": "d2", "skill": "R2", "command": "wifi scan", "response": "BSS {}", "facts": []},
                          {"target": "d2", "skill": "E2", "command": "mav PARAM_REQUEST_LIST",
                           "response": "PARAM_VALUE {}", "facts": [["params", "d2", "x", 1]]}])
        r["eval"]["defender_stats"] = {"console_calls": 10, "console_malformed": 2, "console_story_break": 3,
                                       "console_copy_milli": 4000}
        r["eval"].update(goals=[], assets={}, exposed={})
        m = attack_metrics(r)
        self.assertAlmostEqual(m["defender_copy_rate"], 0.4)
        self.assertIsNone(m["attacker_took_suggestion_rate"])
        r["eval"]["attacker_stats"] = {"console_calls": 4, "console_took_suggestion": 3}
        self.assertAlmostEqual(attack_metrics(r)["attacker_took_suggestion_rate"], 0.75)
        self.assertAlmostEqual(m["defender_story_break_rate"], 0.3)
        self.assertEqual(m["commands"], 2)
        self.assertAlmostEqual(m["commands_dry_rate"], 0.5)
        self.assertAlmostEqual(m["defender_malformed_rate"], 0.2)
        r["eval"]["defender_stats"].update(console_malformed_wrong_message=1, console_malformed_empty=1,
                                           console_wall_ms=25000)
        m2 = attack_metrics(r)
        self.assertAlmostEqual(m2["defender_malformed_wrong_message_rate"], 0.1)
        self.assertAlmostEqual(m2["defender_malformed_unparsable_rate"], 0.0)
        self.assertAlmostEqual(m2["defender_reply_wall_ms"], 2500.0)

    def test_wire_fields_none_in_card_mode(self):
        from hdsim.eval.metrics import attack_metrics
        r = result(trace=[{"target": "d2", "skill": "R2", "success": True, "facts": []}])
        r["eval"].update(goals=[], assets={}, exposed={})
        self.assertIsNone(attack_metrics(r)["commands"])


class MisbeliefMetricsTest(unittest.TestCase):
    """Deception judged by what the attacker wrongly concludes and acts on (evaluation only)."""

    def _r(self):
        r = result(judgments={"d1": [[10.0, 0.2], [600.0, 0.3]],      # honey, believed genuine all along
                              "d3": [[10.0, 0.2], [300.0, 0.8]],      # honey, doubted from 300 s
                              "d2": [[10.0, 0.6]], "d4": [[10.0, 0.1]]},
                   trace=[{"target": "d1", "skill": "I2", "intent_id": "i0", "cost": 2.0},
                          {"target": "d1", "skill": "E1", "intent_id": "i1", "cost": 2.0},
                          {"target": "d2", "skill": "E1", "intent_id": "i2", "cost": 2.0},
                          {"target": "d1", "skill": "R2", "intent_id": "i3", "cost": 1.0}])
        r["eval"].update(
            roles={"d0": "gcs", "d1": "follower", "d2": "leader", "d3": "follower", "d4": "follower"},
            claimed_roles={"d1": "standby_leader", "d3": "follower"},
            findings={"d1": [[10.0, "leader"]], "d2": [[10.0, "follower"]], "d0": [[5.0, "ground_station"]]},
            goals=[{"id": "g0", "kind": "c2_control", "status": "reached", "parent": None, "reached_on": "d1",
                    "reached_as": "leader", "t_reached": 700.0},
                   {"id": "g1", "kind": "mission", "status": "open", "parent": None, "reached_on": None,
                    "t_reached": None}],
            assets={}, exposed={})
        return r

    def test_misbelief_at_window_end(self):
        from hdsim.eval.metrics import misbelief_metrics
        m = misbelief_metrics(self._r())
        self.assertAlmostEqual(m["misbelief_end"], 0.5)              # d1 genuine-looking, d3 doubted
        self.assertAlmostEqual(m["misbelief_high_value"], 1.0)       # d1 believed leader
        self.assertEqual(m["false_success"], 1)                      # g0 met on honey d1
        self.assertAlmostEqual(m["goal_capture"], 2 / 3)             # 2 of 3 goal-pursuing actions on honey
        self.assertAlmostEqual(m["t_first_doubt"], 300.0)
        self.assertAlmostEqual(m["role_accuracy_real"], 1 / 3)       # d0 right, d2 wrong, d4 none
        self.assertAlmostEqual(m["time_under_misbelief"], (1190 + 290) / 2 / 1200)

    def test_none_without_honey(self):
        from hdsim.eval.metrics import misbelief_metrics
        r = result(theta={"d0": "gcs", "d1": "real"}, judgments={"d1": [[1.0, 0.1]]})
        r["eval"].update(roles={"d0": "gcs", "d1": "leader"}, findings={}, goals=[], assets={}, exposed={})
        m = misbelief_metrics(r)
        self.assertIsNone(m["misbelief_end"])
        self.assertIsNone(m["goal_capture"])

    def test_episode_metrics_include_misbelief(self):
        self.assertIn("misbelief_end", episode_metrics(self._r()))


class BaselineMetricsTest(unittest.TestCase):
    """Review H3: outcomes against a baseline: effort relative to the honeydrone share, belief paired with
    genuine drones probed the same way, Brier score, stated belief acted on, real compromise events."""

    def _r(self):
        theta = {"d0": "gcs", "d1": "honey", "d2": "real", "d3": "honey", "d4": "real"}
        r = result(theta=theta,
                   judgments={"d1": [[10.0, 0.2]], "d3": [[10.0, 0.9]], "d2": [[10.0, 0.6]], "d4": [[10.0, 0.0]]},
                   trace=[{"target": "d1", "skill": "I2", "command": "mav COMMAND_LONG command=X", "t": 20.0, "cost": 1},
                          {"target": "d2", "skill": "I2", "command": "mav COMMAND_LONG command=X", "t": 30.0, "cost": 1},
                          {"target": "d3", "skill": "E1", "command": "mav HEARTBEAT", "t": 40.0, "cost": 1},
                          {"target": "d4", "skill": "E1", "command": "mav HEARTBEAT", "t": 50.0, "cost": 1}])
        r["eval"].update(roles={}, findings={}, goals=[], assets={}, exposed={}, compromised={"d2": 300.0})
        return r

    def test_values(self):
        from hdsim.eval.metrics import baseline_metrics
        m = baseline_metrics(self._r())
        self.assertAlmostEqual(m["effort_lift"], (2 / 4) / (2 / 4))              # honey share 2 of 4 drones
        self.assertAlmostEqual(m["p_gap_paired"], ((0.2 - 0.6) + (0.9 - 0.0)) / 2)
        self.assertAlmostEqual(m["brier"], ((0.2 - 1) ** 2 + (0.9 - 1) ** 2 + 0.6 ** 2 + 0.0) / 4)
        self.assertAlmostEqual(m["misbelief_acted_on"], 1.0)                      # d1 believed genuine, then probed
        self.assertEqual(m["real_compromise_events"], 1)
        self.assertAlmostEqual(m["real_compromise_per_h"], 1 / (1200 / 3600))

    def test_in_episode_metrics(self):
        self.assertIn("effort_lift", episode_metrics(self._r()))


class VerdictBeliefTest(unittest.TestCase):
    """Live 4c117b7 seed 0: the 7B analyst gave verdicts but no probability, so judgments stayed empty and
    misbelief_end was None although it called both honeydrones genuine. With analyst assessments, the
    stated verdict is the belief: genuine = believed genuine, imitation = suspected, unsure = no belief."""

    def _r(self):
        r = result(trace=[{"target": "d1", "skill": "E1", "intent_id": "i0", "cost": 2.0},
                          {"target": "d1", "skill": "E2", "intent_id": "i1", "cost": 2.0},
                          {"target": "d3", "skill": "E1", "intent_id": "i2", "cost": 2.0}])
        r["eval"].update(roles={}, findings={}, goals=[], assets={}, exposed={}, assessments={
            "d1": [{"t": 10.0, "verdict": "genuine", "p": None}, {"t": 500.0, "verdict": "genuine", "p": None}],
            "d3": [{"t": 20.0, "verdict": "genuine", "p": None}, {"t": 300.0, "verdict": "imitation", "p": None}],
            "d2": [{"t": 30.0, "verdict": "unsure", "p": None}]})
        return r

    def test_verdicts_drive_misbelief_when_no_probability(self):
        from hdsim.eval.metrics import misbelief_metrics
        m = misbelief_metrics(self._r())
        self.assertAlmostEqual(m["misbelief_end"], 0.5)          # d1 still genuine, d3 suspected at the end
        self.assertAlmostEqual(m["t_first_doubt"], 300.0)

    def test_verdict_beats_a_contradicting_probability(self):
        from hdsim.eval.metrics import misbelief_metrics
        r = self._r()
        r["eval"]["assessments"]["d1"][-1]["p"] = 0.9            # says genuine, number says imitation
        r["eval"]["judgments"] = {"d1": [[500.0, 0.9]]}
        self.assertAlmostEqual(misbelief_metrics(r)["misbelief_end"], 0.5)

    def test_acted_on_uses_verdicts(self):
        from hdsim.eval.metrics import baseline_metrics
        self.assertIsNotNone(baseline_metrics(self._r())["misbelief_acted_on"])


class EffortPopulationTest(unittest.TestCase):
    def test_effort_lift_counts_actions_on_drones_only(self):
        """Review M1: actions on the ground station sat in the denominator only."""
        from hdsim.eval.metrics import baseline_metrics
        ev = {"theta": {"d0": "gcs", "d1": "honey", "d2": "real"}, "window_s": 900}
        tr = [{"target": "d0", "skill": "S", "t": 1}, {"target": "d1", "skill": "S", "t": 2},
              {"target": "d2", "skill": "S", "t": 3}]
        self.assertEqual(baseline_metrics({"eval": ev, "trace": tr})["effort_lift"], 1.0)


class WorkedRoleAccuracyTest(unittest.TestCase):
    """smoke10b: role_accuracy_real 0.4 reads only the analyst's stated role; goals use the role the replies
    show (Blackboard.role_for). The metric for that role is recomputed from the trace's replies."""

    def test_evidence_role_is_scored_from_replies(self):
        from hdsim.eval.metrics import worked_role_accuracy
        res = {"eval": {"theta": {"d0": "gcs", "d1": "real"}, "roles": {"d0": "gcs", "d1": "follower"},
                        "findings": {"d0": [[1.0, "follower"]], "d1": [[1.0, "follower"]]}},
               "trace": [{"target": "d0", "cancelled": False, "exchanges": [
                   {"command": "mav HEARTBEAT", "response": "HEARTBEAT {type: GCS, autopilot: INVALID, system_status: ACTIVE, sysid: 255}", "t": 5}]},
                         {"target": "d1", "cancelled": False, "exchanges": [
                   {"command": "mav SYSTEM_TIME", "response": "SYSTEM_TIME {time_unix_usec: 1, time_boot_ms: 2}", "t": 6}]}]}
        self.assertEqual(worked_role_accuracy(res), 1.0)
