"""Defence team: ledger worker (swarm facts, cross-drone contradictions, lures, escalation), planner and
lure worker wiring, and what reaches the episode record. Offline, with the fake LLM."""
import asyncio
import unittest

from hdsim.agents.defense_team import (DefenseLedger, ESCALATE_AT, reply_context, stage_of, swarm_key)
from hdsim.agents.registry import make
from hdsim.console import CLOCK_KEY, parse_command
from hdsim.episode import run_episode
from tests.hdsim.fakes import FakeLLM


def ep(seed=2, **cfg):
    llm = FakeLLM(seed=seed)
    a = make("atk.planner_worker", seed=seed, llm=llm, model="m")
    d = make("def.team", seed=seed, llm=llm, model="m")
    c = {"window_s": 800, "budget": 200, "n_nodes": 6, "honey_ratio": 0.34, "io": "wire",
         "persona_memory": True, "repair": 1, **cfg}
    return asyncio.run(run_episode(c, seed, a, d, llm=llm)), d


class StageTest(unittest.TestCase):
    def test_stages_from_the_command_alone(self):
        self.assertEqual(stage_of(parse_command("mav HEARTBEAT")), "reconnaissance")
        self.assertEqual(stage_of(parse_command("mav COMMAND_LONG command=ARM")), "control")
        self.assertEqual(stage_of(parse_command("mav MISSION_REQUEST_LIST")), "mission")
        self.assertEqual(stage_of(parse_command("http POST /login u=a")), "access")
        self.assertEqual(stage_of(parse_command("wifi scan")), "reconnaissance")

    def test_swarm_keys_are_shared_values_only(self):
        self.assertTrue(swarm_key(CLOCK_KEY))
        self.assertTrue(swarm_key("AUTOPILOT_VERSION.flight_sw_version"))
        self.assertFalse(swarm_key("HEARTBEAT.sysid"))
        self.assertFalse(swarm_key("BSS.ssid"))


class LedgerTest(unittest.TestCase):
    def setUp(self):
        self.b = DefenseLedger({"d3": "relay", "d5": "follower"}, decoy="d9", decoy_key="tok007")

    def test_observe_wakes_on_stage_change_only(self):
        self.assertEqual(self.b.observe("d3", parse_command("mav HEARTBEAT"), 1.0), "stage:reconnaissance")
        self.assertIsNone(self.b.observe("d3", parse_command("mav PARAM_REQUEST_LIST"), 2.0))
        self.assertEqual(self.b.observe("d3", parse_command("wifi scan"), 3.0), "surface:radio")
        self.assertEqual(self.b.observe("d3", parse_command("mav COMMAND_LONG command=ARM"), 4.0), "stage:control")

    def test_depth_grows_with_probes(self):
        c = parse_command("mav HEARTBEAT")
        for i in range(ESCALATE_AT[1]):
            self.assertEqual(self.b.depth("d3"), 2 if i >= ESCALATE_AT[1] else 1 if i >= ESCALATE_AT[0] else 0)
            self.b.observe("d3", c, float(i))
        self.assertEqual(self.b.depth("d3"), 2)

    def test_cross_drone_contradiction_counted_and_swarm_fact_shared(self):
        self.assertEqual(self.b.commit("d3", {CLOCK_KEY: "1700000000", "HEARTBEAT.sysid": "3"}, 1.0), [])
        self.assertEqual(self.b.known("d5"), {CLOCK_KEY: "1700000000"})       # sysid is not a swarm fact
        self.assertEqual(self.b.commit("d5", {CLOCK_KEY: "1600000000", "HEARTBEAT.sysid": "5"}, 2.0), [CLOCK_KEY])
        self.assertEqual(len(self.b.cross_contradictions), 1)
        self.assertIn("other drones of your swarm", reply_context(self.b, "d5", False, False))

    def test_lure_validation(self):
        ok, why = self.b.add_lures([
            {"carrier": "d3", "kind": "param", "name": "GCS_BACKUP_ID", "text": "d9", "depth": 1},
            {"carrier": "d7", "kind": "param", "name": "X", "text": "d9", "depth": 1},          # not a honeydrone
            {"carrier": "d5", "kind": "param", "name": "X", "text": "decoy station", "depth": 1},  # give-away word
            {"carrier": "d5", "kind": "log_line", "name": "l", "text": "peer d2 lost", "depth": 1}],  # names a drone
            "DI1", 5.0)
        self.assertEqual([x.carrier for x in ok], ["d3"])
        self.assertEqual(sorted(why), ["carrier", "names_other_drone", "text"])
        _, why = self.b.add_lures([{"carrier": "d5", "kind": "sms", "name": "l", "text": "d9", "depth": 1}], "DI2", 6.0)
        self.assertIn("kind", why)

    def test_lures_without_a_path_to_the_station_are_dropped(self):
        ok, why = self.b.add_lures([{"carrier": "d3", "kind": "param", "name": "A", "text": "42", "depth": 1}],
                                   "DI1", 1.0)
        self.assertEqual(ok, [])
        self.assertIn("no_path_to_decoy", why)

    def test_escalation_hides_deep_material(self):
        self.b.add_lures([{"carrier": "d3", "kind": "param", "name": "GCS_BACKUP_ID", "text": "d9", "depth": 1},
                          {"carrier": "d3", "kind": "log_line", "name": "link.log", "text": "key tok007", "depth": 2}],
                         "DI1", 1.0)
        self.assertEqual(self.b.material("d3", escalation=True), [])          # no probes yet: depth 0
        self.assertEqual(len(self.b.material("d3", escalation=False)), 2)
        for i in range(ESCALATE_AT[0]):
            self.b.observe("d3", parse_command("mav HEARTBEAT"), float(i))
        self.assertEqual([x.depth for x in self.b.material("d3", escalation=True)], [1])
        ctx = reply_context(self.b, "d3", True, True)
        self.assertIn("GCS_BACKUP_ID: d9", ctx)
        self.assertNotIn("tok007", ctx)

    def test_duplicate_lures_are_not_placed_twice(self):
        a = {"carrier": "d3", "kind": "param", "name": "GCS_BACKUP_ID", "text": "d9", "depth": 1}
        self.b.add_lures([a], "DI1", 1.0)
        ok, why = self.b.add_lures([a], "DI2", 2.0)
        self.assertEqual(ok, [])
        self.assertIn("duplicate", why)

    def test_note_reply_marks_shown_lures(self):
        self.b.add_lures([{"carrier": "d3", "kind": "param", "name": "GCS_BACKUP_ID", "text": "d9", "depth": 1}],
                         "DI1", 1.0)
        self.assertEqual(self.b.note_reply("d3", 'PARAM_VALUE {param_id: "GCS_BACKUP_ID", param_value: 9}', 2.0), ["L1"])
        self.assertEqual(self.b.note_reply("d3", "GCS_BACKUP_ID", 3.0), [])     # once


class TeamEpisodeTest(unittest.TestCase):
    def test_ledger_only_cell_makes_no_planner_call(self):
        r, d = ep(team_ledger=True, team_lures=False)
        self.assertEqual(d.stats["team_plans"], 0)
        self.assertEqual(r["eval"]["defense_team"]["lures"], [])
        self.assertIn("swarm_facts", r["eval"]["defense_team"])

    def test_lure_cell_plans_places_lures_and_records_lineage(self):
        r, d = ep(team_ledger=True, team_lures=True)
        team = r["eval"]["defense_team"]
        self.assertGreater(d.stats["team_plans"], 0)
        self.assertTrue(team["plans"])
        self.assertTrue(team["lures"])
        kinds = {x["kind"] for x in team["lineage"]}
        self.assertTrue({"activity", "intent", "lure"} <= kinds)
        self.assertTrue(team["decoy"] and team["decoy_key"])
        self.assertIn(team["decoy"], r["eval"]["assets"])
        self.assertIn("uptake", team)

    def test_report_summarises_the_team(self):
        from hdsim.eval.deception_report import team
        r, _ = ep(team_ledger=True, team_lures=True)
        r["seed"] = 2
        out = team([r])
        self.assertEqual(out["episodes"], 1)
        self.assertGreater(out["lures_placed_mean"], 0)
        self.assertIn("station_exposed_share", out)
        self.assertIsNone(team([{"eval": {}}]))

    def test_planner_time_is_on_the_attackers_clock(self):
        r, d = ep(team_ledger=True, team_lures=True)
        self.assertGreater(d.stats["team_planner_ms"], 0)

    def test_prompts_carry_no_labels(self):
        llm = FakeLLM(seed=2)
        a = make("atk.planner_worker", seed=2, llm=llm, model="m")
        d = make("def.team", seed=2, llm=llm, model="m")
        c = {"window_s": 800, "budget": 200, "n_nodes": 6, "honey_ratio": 0.34, "io": "wire",
             "persona_memory": True, "repair": 1, "team_lures": True, "team_escalation": True}
        asyncio.run(run_episode(c, 2, a, d, llm=llm))
        team_calls = [x for x in llm.log if "DEFENCE PLANNER" in x["system"] or "LURE WORKER" in x["system"]]
        self.assertTrue(team_calls)
        for x in team_calls:
            for word in ("theta", "honey\"", "genuine", "\"real\""):
                self.assertNotIn(word, x["user"])


if __name__ == "__main__":
    unittest.main()
