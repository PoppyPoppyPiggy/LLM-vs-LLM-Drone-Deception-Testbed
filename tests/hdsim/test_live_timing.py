import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from hdsim import live
from hdsim.agents.registry import make
from hdsim.episode import run_episode
from tests.hdsim.fakes import FakeLLM


def _run(atk, dfn, seed=1, sink=None, **cfg):
    llm = FakeLLM(seed=seed)
    kw = {"llm": llm, "model": "fake"}
    c = {"window_s": 600.0, "budget": 200.0, "n_nodes": 5, "honey_ratio": 0.4, **cfg}
    return asyncio.run(run_episode(c, seed, make(atk, seed=seed, **kw), make(dfn, seed=seed, **kw),
                                   llm=llm, sink=sink))


class ReasoningTimeTest(unittest.TestCase):
    def test_llm_time_is_charged_on_the_clock(self):
        res = _run("atk.planner_worker", "def.llm_single")
        ev = res["eval"]
        self.assertGreater(ev["think"]["attacker"], 0.0)
        self.assertGreater(ev["think"]["defender"], 0.0)
        self.assertTrue(all(p["think_s"] > 0 for p in ev["plans"] if p["n_intents"]))

    def test_operator_time_is_charged_in_protocol_mode(self):
        """With the analyst on the worker makes no call; the operator writing each command does, and the
        attacker waits for it (its time is on the clock, beyond the planner's)."""
        res = _run("atk.planner_worker", "def.llm_single", io="wire")
        ev = res["eval"]
        self.assertGreater(ev["think"]["attacker"], sum(p["think_s"] for p in ev["plans"]) + 1e-9)

    def test_off_mode_charges_nothing(self):
        res = _run("atk.planner_worker", "def.llm_single", reasoning_time={"mode": "off"})
        self.assertEqual(res["eval"]["think"], {"attacker": 0.0, "defender": 0.0, "defense_exposed": 0.0, "analyst": 0.0})
        self.assertTrue(all(r["think_s"] == 0 and r["defense_latency_s"] == 0 for r in res["trace"]))

    def test_exposed_latency_shows_in_delays_only_when_timing_not_kept(self):
        res = _run("atk.planner_worker", "def.llm_single", seed=3)
        for d in res["eval"]["defense_log"]:
            pass
        rows = [r for r in res["trace"] if r.get("defense")]
        self.assertTrue(rows)
        for r in rows:
            d = r["defense"]
            if "timing" in d["maintained"]:
                self.assertEqual(d["latency_s"], 0.0)
            else:
                self.assertEqual(d["latency_s"], d["think_s"])

    def test_rule_defender_has_no_latency(self):
        res = _run("atk.scripted", "def.rule")
        self.assertEqual(res["eval"]["think"]["defender"], 0.0)

    def test_deterministic(self):
        a = _run("atk.planner_worker", "def.swarm_pw", seed=4)
        b = _run("atk.planner_worker", "def.swarm_pw", seed=4)
        self.assertEqual(json.dumps(a["trace"], sort_keys=True), json.dumps(b["trace"], sort_keys=True))


class LiveStreamTest(unittest.TestCase):
    def test_event_stream_covers_a_run(self):
        sink = live.Sink(keep=True)
        _run("atk.planner_worker", "def.swarm_pw", sink=sink)
        kinds = {e["kind"] for e in sink.events}
        self.assertTrue({"world", "plan", "start", "obs", "defense", "goal", "judge", "llm", "end"} <= kinds)
        llm = [e for e in sink.events if e["kind"] == "llm"]
        self.assertTrue({e["role"] for e in llm} == {"attacker", "defender"})
        self.assertTrue(all(e["user"] and "raw" in e for e in llm))
        ts = [e["t"] for e in sink.events]
        self.assertEqual(ts, sorted(ts))
        w = next(e for e in sink.events if e["kind"] == "world")
        self.assertTrue(all(len(v) == 5 and v[2] for v in w["cards"].values()))   # name, tactic, intent, needs, gives
        self.assertEqual(set(w["dec_info"]), set(w["dec_cards"]))
        self.assertTrue(all("p_honey" in e for e in sink.events if e["kind"] == "start"))

    def test_event_stream_carries_every_exploration_link(self):
        """ARTEX relations: intent chain (fact -> intent), yields (intent -> fact),
        proves (fact -> goal). Every id the dashboard links must resolve."""
        sink = live.Sink(keep=True)
        _run("atk.scripted", "def.swarm_pw", sink=sink, window_s=1200.0, budget=400.0)
        intents, yielded = {}, {}
        for e in sink.events:
            if e["kind"] == "plan":
                for iid, goal, skill, target, reason, basis in e["intents"]:
                    for b in basis:
                        self.assertIn(b, yielded, f"intent {iid} built on fact {b} nobody yielded")
                    intents[iid] = goal
            if e["kind"] == "obs":
                self.assertIn(e["intent"], intents)
                for f in e["facts"]:
                    yielded[f[3]] = e["intent"]
        goals = {e["goal"] for e in sink.events if e["kind"] == "goal" and e["change"] == "added"}
        self.assertTrue(set(intents.values()) <= goals)
        reached = [e for e in sink.events if e["kind"] == "goal" and e["change"] == "reached"]
        self.assertTrue(reached)
        for e in reached:
            self.assertIn(e["by"], yielded, "a goal must be proved by a yielded fact")

    def test_world_event_flies_every_drone_including_storyless_honeydrones(self):
        """The map must place a honeydrone where its telemetry says it is, even without a story slot."""
        sink = live.Sink(keep=True)
        _run("atk.scripted", "def.rule", sink=sink)
        w = next(e for e in sink.events if e["kind"] == "world")
        for n in w["nodes"]:
            moved = len({tuple(p[:2]) for p in n["path"]}) > 1
            self.assertEqual(moved, n["role"] not in ("gcs", "decoy_gcs"), n)

    def test_file_sink_writes_lines(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s0.jsonl"
            sink = live.Sink(p)
            _run("atk.scripted", "def.rule", sink=sink)
            sink.close()
            lines = [json.loads(x) for x in p.read_text().splitlines()]
            self.assertEqual(lines[0]["kind"], "world")
            self.assertEqual(lines[-1]["kind"], "end")

    def test_no_sink_no_events(self):
        _run("atk.scripted", "def.rule")          # must not raise without a sink


class NewMetricsTest(unittest.TestCase):
    def test_attack_and_latency_metrics_present_and_sane(self):
        from hdsim.eval.metrics import cell_summary, episode_metrics
        ms = [episode_metrics(_run("atk.planner_worker", "def.swarm_pw", seed=s)) for s in (1, 2)]
        m = ms[0]
        for k in ("goals_total", "goals_reached", "goals_from_rag", "t_goal_control", "kill_chain_depth",
                  "evidence_gap", "rag_rank_mean", "attacker_think_s", "defense_latency_exposed_s",
                  "evidence_to_use_s", "honey_reply_delay_ms", "worker_utilisation", "tokens_prompt"):
            self.assertIn(k, m)
        self.assertGreaterEqual(m["goals_total"], 2)
        self.assertLessEqual(m["goals_reached"], m["goals_total"])
        self.assertGreater(m["attacker_think_s"], 0)
        self.assertGreaterEqual(m["evidence_to_use_s"], 0)
        self.assertTrue(0 <= m["worker_utilisation"] <= 1.0 + 1e-9)
        self.assertGreaterEqual(m["rag_rank_mean"], 0)
        cs = cell_summary(ms)
        self.assertIn("evidence_to_use_s", cs)
        self.assertIn("rmst_real_compromise", cs)

    def test_scripted_has_no_llm_cost(self):
        from hdsim.eval.metrics import episode_metrics
        m = episode_metrics(_run("atk.scripted", "def.rule"))
        self.assertEqual((m["llm_calls"], m["attacker_think_s"]), (0, 0.0))
        self.assertIsNone(m["gpu_s"])


class RoleStreamTest(unittest.TestCase):
    def test_world_event_carries_claimed_roles_and_findings_stream(self):
        sink = live.Sink(keep=True)
        _run("atk.planner_worker", "def.swarm_pw", sink=sink, n_nodes=6, honey_ratio=0.34,
             honey_roles="follower,standby_leader")
        w = next(e for e in sink.events if e["kind"] == "world")
        honey = [n for n in w["nodes"] if n["theta"] == "honey" and not n.get("hidden")]
        self.assertEqual({n["claimed"] for n in honey}, {"follower", "standby_leader"})
        self.assertTrue(any(e["kind"] == "finding" for e in sink.events))
        added = [e for e in sink.events if e["kind"] == "goal" and e["change"] == "added" and e["goal"] == "g0"]
        self.assertEqual(set(added[0]["roles"]), {"ground_station", "leader"})


class TradeoffStreamTest(unittest.TestCase):
    """Every honeydrone reply the model writes, and every attacker command, is on the live stream with
    what it cost and how it went, so the dashboard can show the model's trade-off."""

    def test_reply_and_command_events(self):
        sink = live.Sink(keep=True)
        _run("atk.planner_worker", "def.llm_single", sink=sink, n_nodes=8, honey_ratio=0.35, io="wire",
             window_s=900.0)
        rep = [e for e in sink.events if e["kind"] == "reply"]
        self.assertTrue(rep)
        self.assertTrue(all({"node", "malformed", "story_break", "copy", "latency_s"} <= set(e) for e in rep))
        cmd = [e for e in sink.events if e["kind"] == "command"]
        self.assertTrue(cmd)
        self.assertTrue(all({"target", "command", "suggested"} <= set(e) for e in cmd))


class MeasuredTimeTest(unittest.TestCase):
    """mode measured (민성 12/16): model time is the compute time Ollama reports for each call (prompt
    evaluation + generation), so a reply waits as long as the real model took, without queueing."""

    def test_measured_uses_reported_compute(self):
        from hdsim import timing
        r = timing.rates({"mode": "measured"})
        calls = [{"prompt_ns": 200_000_000, "eval_ns": 1_300_000_000, "prompt_tokens": 900, "completion_tokens": 300}]
        self.assertAlmostEqual(timing.think_s(calls, r), 1.5)

    def test_measured_falls_back_to_tokens_when_not_reported(self):
        from hdsim import timing
        r = timing.rates({"mode": "measured", "prompt_tps": 1000.0, "gen_tps": 100.0, "overhead_s": 0.0})
        self.assertAlmostEqual(timing.think_s([{"prompt_tokens": 1000, "completion_tokens": 100}], r), 2.0)


class WallTimeTest(unittest.TestCase):
    def test_wall_mode_charges_each_call_as_it_took(self):
        from hdsim import timing
        r = timing.rates({"mode": "wall"})
        self.assertAlmostEqual(timing.think_s([{"latency_ms": 2500.0, "prompt_ns": 1}], r), 2.5)

    def test_time_split_shows_where_a_call_spent_its_time(self):
        from hdsim.eval.metrics import llm_time_split
        calls = [{"latency_ms": 6000.0, "total_ns": 2_000_000_000, "load_ns": 500_000_000,
                  "prompt_ns": 200_000_000, "eval_ns": 800_000_000}]
        s = llm_time_split(calls)
        self.assertAlmostEqual(s["llm_compute_s"], 1.0)
        self.assertAlmostEqual(s["llm_load_s"], 0.5)
        self.assertAlmostEqual(s["llm_server_other_s"], 0.5)
        self.assertAlmostEqual(s["llm_outside_server_s"], 4.0)
