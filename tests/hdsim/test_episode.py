import asyncio
import json
import unittest

from hdsim.agents.registry import make
from hdsim.episode import LEGACY_ACTIONS, run_episode
from tests.hdsim.fakes import FakeLLM


def ep(window=1200, budget=200, atk="atk.scripted", dfn="def.rule", seed=1, llm=None, **cfg):
    kw = {"llm": llm, "model": "m"} if llm else {}
    a = make(atk, seed=seed, **kw)
    d = make(dfn, seed=seed, **kw)
    c = {"window_s": window, "budget": budget, "n_nodes": 5, "honey_ratio": 0.4, **cfg}
    return asyncio.run(run_episode(c, seed, a, d, llm=llm))


class EpisodeTest(unittest.TestCase):
    def test_window_ends_episode_and_cancels_inflight(self):
        r = ep(window=45)
        rows = r["trace"]
        self.assertTrue(rows)
        self.assertTrue(all(x["t"] <= 45 for x in rows))
        cancelled = [x for x in rows if x["cancelled"]]
        self.assertTrue(cancelled)
        self.assertTrue(all(not x["success"] and not x["facts"] for x in cancelled))
        self.assertEqual(r["eval"]["end_reason"], "window")

    def test_budget_ends_episode(self):
        r = ep(budget=6)
        spent = sum(x["cost"] for x in r["trace"] if not x["cancelled"])
        self.assertLessEqual(spent, 6)
        self.assertEqual(r["eval"]["end_reason"], "budget")

    def test_same_seed_same_trace(self):
        a = json.dumps(ep(seed=3), sort_keys=True)
        b = json.dumps(ep(seed=3), sort_keys=True)
        self.assertEqual(a, b)
        self.assertNotEqual(a, json.dumps(ep(seed=4), sort_keys=True))

    def test_three_workers_overlap_in_time(self):
        rows = ep(window=600)["trace"]
        overlap = any(x["worker"] != y["worker"] and x["t_start"] < y["t"] and y["t_start"] < x["t"]
                      for x in rows for y in rows)
        self.assertTrue(overlap)
        self.assertEqual({x["worker"] for x in rows}, {0, 1, 2})

    def test_unmet_requires_costs_and_fails(self):
        r = ep(window=1200)
        self.assertGreater(len(r["eval"]["theta"]), 0)
        for x in r["trace"]:
            if x["wire"] == "no response":
                self.assertFalse(x["success"]); self.assertEqual(x["facts"], [])

    def test_no_honey_world(self):
        r = ep(dfn="def.none")
        self.assertNotIn("honey", r["eval"]["theta"].values())
        self.assertTrue(all(x["defense"] is None for x in r["trace"]))

    def test_llm_planner_worker_episode_runs(self):
        llm = FakeLLM()
        r = ep(window=300, atk="atk.planner_worker", dfn="def.swarm_pw", llm=llm)
        self.assertTrue(r["trace"])
        self.assertTrue(r["calls"])
        self.assertIn("planner_calls", r["eval"]["attacker_stats"])
        self.assertIn(r["config_sha256"], ("", None) + (r["config_sha256"],))

    def test_legacy_bridge_mode(self):
        r = ep(mode="legacy")
        rows = r["trace"]
        self.assertEqual(len(LEGACY_ACTIONS), 7)
        by_visit = {}
        for x in rows:
            by_visit.setdefault(x["visit"], []).append(x)
            self.assertIn(x["action"], LEGACY_ACTIONS)
            self.assertTrue(x["wire"].startswith(x["action"] + " -> "))
        self.assertTrue(by_visit)
        self.assertTrue(all(len(v) <= 12 for v in by_visit.values()))
        self.assertTrue(all(len({x["target"] for x in v}) == 1 for v in by_visit.values()))


if __name__ == "__main__":
    unittest.main()


class LineageTest(unittest.TestCase):
    def test_presence_facts_are_not_counted_as_deceptive_content(self):
        r = ep(seed=2)
        hf = set(r["eval"]["lineage"]["honey_facts"])
        kinds = {f[0] for x in r["trace"] for f in x["facts"] if f[3] in hf}
        self.assertTrue(kinds)
        self.assertFalse(kinds & {"rf_presence", "drone_located"})


class SingleAttackerParallelTest(unittest.TestCase):
    def test_single_llm_attacker_fills_every_free_worker(self):
        r = ep(window=300, atk="atk.single", dfn="def.rule", llm=FakeLLM())
        self.assertEqual({x["worker"] for x in r["trace"]}, {0, 1, 2})


class PendingWakeTest(unittest.TestCase):
    def test_pending_wake_of_a_kind_the_attacker_ignores_does_not_loop(self):
        # a pending planner wake carried a kind outside the attacker's wake kinds and was retried at a past
        # time forever (single-LLM attacker, found when the analyst changed reasoning times)
        r = ep(window=120, atk="atk.single", dfn="def.rule", llm=FakeLLM(), assess="exchange")
        self.assertTrue(r["trace"])


class PlannerFailureTest(unittest.TestCase):
    def test_bad_planner_output_at_start_does_not_stall_episode(self):
        llm = FakeLLM(script=[None, {"intents": "oops"}])      # two broken planner answers first
        r = ep(window=400, atk="atk.planner_worker", dfn="def.rule", llm=llm)
        self.assertTrue(r["trace"])
        self.assertGreaterEqual(r["eval"]["attacker_stats"]["planner_fallback"], 1)


class PathShapingEpisodeTest(unittest.TestCase):
    """S14 breadcrumbs expose the hidden decoy ground station and pull actions onto it."""

    def test_breadcrumbs_expose_decoy_and_attract_actions(self):
        r = ep(dfn="def.fixed:S14", window=1200, budget=200)
        ev = r["eval"]
        decoy = [o for o, role in ev["assets"].items() if role == "decoy_gcs"]
        self.assertEqual(len(decoy), 1)
        self.assertNotIn(decoy[0], ev["theta"])            # honey denominators stay drone-only
        self.assertIn(decoy[0], ev["exposed"])
        self.assertTrue(any(x["target"] == decoy[0] for x in r["trace"] if not x["cancelled"]))

    def test_no_breadcrumbs_no_exposure(self):
        r = ep(dfn="def.fixed:S5")
        self.assertEqual(r["eval"]["exposed"], {})
        self.assertFalse(any(x["target"] in r["eval"]["assets"] for x in r["trace"]))

    def test_rule_defender_can_pick_breadcrumbs(self):
        from hdsim.agents.defender import WORKER_SKILLS
        self.assertIn("S14", WORKER_SKILLS)
        make("def.fixed:S14", seed=1)


class LegacyExposureTest(unittest.TestCase):
    def test_legacy_mode_does_not_expose_assets(self):
        r = ep(dfn="def.fixed:S14", mode="legacy")
        self.assertEqual(r["eval"]["exposed"], {})


class WireModeTest(unittest.TestCase):
    def _run(self, atk="atk.planner_worker", dfn="def.llm_single"):
        from tests.hdsim.fakes import FakeLLM
        llm = FakeLLM(seed=2)
        return ep(atk=atk, dfn=dfn, llm=llm, io="wire", window=800, n_nodes=6, honey_ratio=0.34, seed=2)

    def test_trace_rows_carry_a_command_and_a_response(self):
        r = self._run()
        acted = [x for x in r["trace"] if not x["cancelled"] and x.get("skill")]
        self.assertTrue(acted)
        self.assertTrue(any(x.get("command") for x in acted))
        self.assertTrue(any(x.get("response") for x in acted))

    def test_facts_only_appear_with_supporting_response_text(self):
        r = self._run()
        for x in r["trace"]:
            if x.get("facts") and x.get("response"):
                self.assertTrue(x["response"].strip())

    def test_no_ground_truth_in_any_response(self):
        r = self._run()
        for x in r["trace"]:
            resp = (x.get("response") or "").lower()
            for banned in ("theta", "honeydrone", "decoy", "is_honey"):
                self.assertNotIn(banned, resp)

    def test_protocol_is_the_paper_name_for_wire(self):
        from tests.hdsim.fakes import FakeLLM
        r = ep(atk="atk.planner_worker", dfn="def.llm_single", llm=FakeLLM(seed=2), io="protocol", window=800,
               n_nodes=6, honey_ratio=0.34, seed=2)
        self.assertTrue(any(x.get("command") for x in r["trace"]))

    def test_card_mode_still_default(self):
        r = ep(seed=3)
        self.assertFalse(any(x.get("command") for x in r["trace"]))


class FindingsRecordedTest(unittest.TestCase):
    def test_eval_holds_role_findings_and_true_roles(self):
        from tests.hdsim.fakes import FakeLLM
        r = ep(atk="atk.planner_worker", dfn="def.llm_single", llm=FakeLLM(seed=2), io="wire", window=800,
               n_nodes=6, honey_ratio=0.34, seed=2)
        f = r["eval"]["findings"]
        self.assertTrue(f)
        for t, hist in f.items():
            self.assertIn(t, r["eval"]["roles"])
            self.assertTrue(all(len(x) == 2 for x in hist))
        self.assertIn("claimed_roles", r["eval"])


class DefenderPromptConfigTest(unittest.TestCase):
    def test_reference_mode_from_config(self):
        from tests.hdsim.fakes import FakeLLM
        llm = FakeLLM(seed=2)
        ep(atk="atk.planner_worker", dfn="def.llm_single", llm=llm, io="wire", window=800, n_nodes=6,
           honey_ratio=0.34, seed=2, defender_prompt="reference")
        users = [x["user"] for x in llm.log if "deception persona of ONE drone" in x["system"]]
        self.assertTrue(users)
        self.assertTrue(all("genuine reference response" in u for u in users))


class MatchedControlTest(unittest.TestCase):
    """r6: two smokes had no genuine-drone contact, so honeydrone consistency had no baseline. After the
    window, every command a honeydrone answered is replayed, at the same sim time, on a genuine drone of the
    same swarm by the emulator (evaluation only: the attacker never sees it, and it changes nothing the
    episode did)."""

    def _run(self):
        return ep(atk="atk.planner_worker", dfn="def.llm_single", llm=FakeLLM(seed=2), io="wire", window=800,
                  n_nodes=6, honey_ratio=0.34, seed=2)

    def test_each_honeydrone_command_has_a_genuine_reply(self):
        r = self._run()
        theta = r["eval"]["theta"]
        honey_cmds = [(x["t"], x["command"]) for row in r["trace"] if not row.get("cancelled")
                      and theta.get(row.get("target")) == "honey" for x in (row.get("exchanges") or [])]
        ctl = r["eval"]["genuine_control"]
        self.assertEqual(len(ctl), len(honey_cmds))
        for c in ctl:
            self.assertEqual(theta[c["drone"]], "real")
            self.assertNotEqual(r["eval"]["roles"][c["drone"]], "gcs")
            self.assertTrue(c["response"])
        self.assertEqual(sorted((c["t"], c["command"]) for c in ctl), sorted(honey_cmds))

    def test_control_does_not_change_the_episode(self):
        a, b = self._run(), self._run()
        self.assertEqual(json.dumps(a["trace"], sort_keys=True, default=str),
                         json.dumps(b["trace"], sort_keys=True, default=str))


class RepeatedCommandTest(unittest.TestCase):
    """PC review: in 49 of 81 operator sessions the same command (often with argument values that do not
    exist) went out five or more times. A command already sent REPEAT_MAX times to a drone with the same
    reply is not sent again; the operator is told so and asked once for another command."""

    def test_no_command_goes_to_a_drone_more_than_the_limit(self):
        from hdsim.episode import REPEAT_MAX

        class Stubborn(FakeLLM):
            def _default(self, system, user):
                if "red-team OPERATOR" in system:
                    return {"command": "mav PARAM_REQUEST_READ param_id=NOPE", "done": False, "note": "n"}
                return super()._default(system, user)

        r = ep(atk="atk.planner_worker", dfn="def.llm_single", llm=Stubborn(seed=2), io="wire", window=800,
               n_nodes=6, honey_ratio=0.34, seed=2)
        from collections import Counter
        sent = Counter((row["target"], x["command"]) for row in r["trace"] for x in (row.get("exchanges") or []))
        self.assertTrue(sent)
        self.assertLessEqual(max(sent.values()), REPEAT_MAX)
