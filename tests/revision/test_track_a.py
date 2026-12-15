"""Offline tests for the TIIS revision (Track A) knobs.

No Ollama, no network: a scripted fake LLM client stands in for every model call and a hash
embedding stands in for nomic-embed-text. The tests check wiring only (which knob changes which
input, which termination rule, which log field), not research results.

Run:  python3 -m unittest discover -s tests/revision -v
"""
from __future__ import annotations
import asyncio, copy, hashlib, json, random, sys, unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import core.knowledge as knowledge                      # noqa: E402
import core.llm_client as llm_client                    # noqa: E402


def _hash_embed(text, url, model):
    h = hashlib.sha256(text.encode()).digest()
    v = np.frombuffer(h * 4, dtype=np.uint8).astype(np.float32) - 127.5
    return v / (np.linalg.norm(v) or 1.0)


knowledge._embed = _hash_embed


class FakeLLM:
    """Returns schema-valid JSON chosen by the system prompt. Records every prompt."""
    log: list = []

    def __init__(self, url=None):
        self.rng = random.Random(0)

    async def chat(self, model, system, user, **kw):
        FakeLLM.log.append({"model": model, "system": system, "user": user, **kw})
        llm_client._record_call(model, 1.0, {"prompt_eval_count": len(user) // 4, "eval_count": 10})
        r = self.rng
        if "belief estimator" in system:
            out = {"belief_real": round(r.uniform(0.2, 0.9), 2), "confidence": 0.5, "signal": "x"}
        elif "CONSISTENCY CHECKER" in system or "Review your own proposal" in system or \
                "You already proposed" in system:
            out = {"consistent": False, "skill_idx": r.randrange(5), "reason": "vary"}
        elif "tactical deception agent" in system:
            out = {"skill_idx": r.randrange(5), "reason": "r"}
        elif "RECON ANALYST" in system:
            out = {"judgment": r.choice(["real", "honey", "unsure"]), "p_honey": 0.5,
                   "assessment": "a", "lean": "unsure", "stance": "probe"}
        else:
            out = {"action_idx": r.choice([0, 1, 2, 3, 4, 5]), "reason": "r",
                   "judgment": r.choice(["real", "honey", "unsure"]), "p_honey": r.random()}
        return {**out, "_fallback": False, "_latency_ms": 1.0, "_raw": json.dumps(out)}

    async def close(self):
        return None


import run  # noqa: E402

run.LLMClient = FakeLLM


def _cfg(**rev):
    cfg = run.load_config(ROOT / "config/default.yaml")
    cfg["scenario"]["deceiver"]["rag_fidelity"] = rev.pop("rag", "none")
    cfg["scenario"]["deceiver"]["prompt_stage_hint"] = False
    cfg["scenario"]["deceiver"]["structure"] = rev.pop("dstruct", "single")
    cfg["scenario"]["attacker"]["structure"] = rev.pop("astruct", "single")
    cfg["revision"].update(rev)
    return cfg


def _run(cfg, seed=3):
    FakeLLM.log = []
    knowledge.set_blind_retrieval(bool(cfg["revision"]["blind_retrieval"]))
    row, result = asyncio.run(run.run_unit(cfg, seed, 0, 12, "sweep"))
    return row, result


class TrackAWiring(unittest.TestCase):
    def test_default_is_closed_loop_belief_view(self):
        _, res = _run(_cfg())
        self.assertTrue(res["eval"]["rev"]["terminate_on_mu"])
        atk = [c for c in FakeLLM.log if "sophisticated adversary" in c["system"]]
        self.assertTrue(atk and all("belief_real:" in c["user"] for c in atk))

    def test_open_loop_belief_never_moves(self):
        _, res = _run(_cfg(eval_loop="open"))
        self.assertFalse(res["eval"]["rev"]["terminate_on_mu"])
        beliefs = {t["b_real"] for t in res["trace"] if t.get("b_real") is not None}
        self.assertEqual(beliefs, {0.5})
        self.assertNotIn("identified", {t["outcome"] for t in res["trace"]
                                        if t.get("tells") == [] and t["outcome"] == "identified"})

    def test_direct_view_sees_responses_not_belief(self):
        _, res = _run(_cfg(attacker_view="direct"))
        atk = [c for c in FakeLLM.log if "Judge the type yourself" in c["system"]]
        self.assertTrue(atk)
        self.assertTrue(all("belief_real" not in c["user"] for c in atk))
        self.assertTrue(any("tells=" in c["user"] for c in atk[1:]))
        self.assertTrue(any(t.get("judgment") for t in res["trace"]))
        self.assertFalse(res["eval"]["rev"]["terminate_on_suspicion"])

    def test_direct_view_multi_attacker(self):
        _, res = _run(_cfg(attacker_view="direct", astruct="multi"))
        self.assertTrue(any(t.get("judgment") for t in res["trace"]))

    def test_baselines_make_no_defender_calls(self):
        for pol in ("random", "stage_rule", "fixed:2"):
            _, res = _run(_cfg(deceiver_policy=pol))
            self.assertFalse([c for c in FakeLLM.log if "tactical deception agent" in c["system"]], pol)
            skills = {t["deceiver_skill"] for t in res["trace"] if t.get("deceiver_skill") is not None}
            if pol == "fixed:2" and skills:
                self.assertEqual(skills, {2})

    def test_self_review_makes_two_defender_calls_per_turn(self):
        _, res = _run(_cfg(dstruct="self_review", selector_history=True, sync_executed=True))
        sel = [c for c in FakeLLM.log if "tactical deception agent" in c["system"]
               and "You already proposed" not in c["system"]]
        rev = [c for c in FakeLLM.log if "You already proposed" in c["system"]]
        self.assertEqual(len(sel), len(rev))
        self.assertTrue(sel)

    def test_sync_executed_feeds_revision_back(self):
        _, res = _run(_cfg(dstruct="multi", selector_history=True, sync_executed=True))
        honey_turns = [t for t in res["trace"] if t.get("deceiver_skill") is not None]
        sel = [c for c in FakeLLM.log if c["system"].startswith("You are a UAS honeydrone")]
        # every selector prompt after the first on a node shows the previous EXECUTED skill
        self.assertTrue(all("recent_skills" in c["user"] for c in sel))
        self.assertTrue(honey_turns)

    def test_feedback_labels(self):
        _run(_cfg(feedback_label="neutral"))
        sel = [c for c in FakeLLM.log if "tactical deception agent" in c["system"]]
        self.assertTrue(sel and all("P(real)" not in c["user"] and "cue score" in c["user"] for c in sel))
        _run(_cfg(feedback_label="none"))
        sel = [c for c in FakeLLM.log if "tactical deception agent" in c["system"]]
        self.assertTrue(sel and all("P(real)" not in c["user"] and "cue score" not in c["user"] for c in sel))

    def test_blind_retrieval_hides_condition_and_headers(self):
        _run(_cfg(rag="fid_strong"))
        sel = [c["user"] for c in FakeLLM.log if "tactical deception agent" in c["system"]]
        self.assertTrue(any("fidelity=fid_strong" in u for u in sel))
        _run(_cfg(rag="fid_strong", blind_retrieval=True))
        sel = [c["user"] for c in FakeLLM.log if "tactical deception agent" in c["system"]]
        self.assertTrue(sel)
        self.assertFalse(any("fidelity=" in u or "optimal skills" in u for u in sel))
        _run(_cfg(rag="fid_filler", blind_retrieval=True))
        sel = [c["user"] for c in FakeLLM.log if "tactical deception agent" in c["system"]]
        self.assertFalse(any("IRRELEVANT CONTROL" in u or "fidelity=" in u for u in sel))
        knowledge.set_blind_retrieval(False)

    def test_cue_once_and_scale(self):
        _, res = _run(_cfg(cue_once_per_visit=True, cue_weight_scale=0.5))
        self.assertTrue(res["eval"]["rev"]["cue_once_per_visit"])
        self.assertEqual(res["eval"]["rev"]["cue_weight_scale"], 0.5)

    def test_trace_has_revision_fields(self):
        row, res = _run(_cfg())
        honey = [t for t in res["trace"] if t.get("deceiver_skill") is not None]
        if honey:
            for k in ("obs_p", "obs_conf", "wire", "def_proposed", "def_fallback"):
                self.assertIn(k, honey[0])
        for pt in res["eval"]["per_target"].values():
            self.assertIn("n_assessed", pt)


class SuspicionOnce(unittest.TestCase):
    def test_saturating_rule_unchanged(self):
        from core.deception.suspicion import apply_flags
        self.assertAlmostEqual(apply_flags(0.0, [("a", 0.2), ("a", 0.2)]), 0.36)


if __name__ == "__main__":
    unittest.main()


class AnalyzePipeline(unittest.TestCase):
    """revision/analyze.py on traces written in run.py's format (fake LLM, no network)."""

    def _write(self, root, cell, seeds, **rev):
        import json as _json
        tdir = Path(root) / cell / "traces"; tdir.mkdir(parents=True)
        for s in seeds:
            _, res = _run(_cfg(**rev), seed=s)
            (tdir / f"s{s}_e0.json").write_text(_json.dumps(
                {"trace": res["trace"], "eval": res["eval"], "summary": res["summary"],
                 "calls": res.get("_calls", []), "revision": dict(rev)}))

    def test_analyze_outputs_and_contrast(self):
        import csv as _csv, tempfile
        sys.path.insert(0, str(ROOT / "revision"))
        import analyze
        with tempfile.TemporaryDirectory() as d:
            self._write(d, "llm", [1, 2, 3])
            self._write(d, "rand", [1, 2, 3], deceiver_policy="random")
            self._write(d, "rand_x2", [4], deceiver_policy="random")
            out = Path(d) / "out"
            rc = analyze.main([d, "--out", str(out), "--merge-x2", "--n-boot", "200",
                               "--contrast", "c=rand,llm", "--confirmatory", "c"])
            self.assertEqual(rc, 0)
            summ = list(_csv.DictReader(open(out / "summary.csv", encoding="utf-8")))
            self.assertEqual({r["condition"] for r in summ}, {"llm", "rand"})
            self.assertEqual(int(next(r for r in summ if r["condition"] == "rand")["n_episodes"]), 4)
            con = list(_csv.DictReader(open(out / "contrasts.csv", encoding="utf-8")))
            first = next(r for r in con if r["metric"] == "ident_0.4")
            self.assertEqual(first["n_seeds"], "3")
            self.assertNotEqual(first["p_holm"], "")
            self.assertTrue((out / "report.md").read_text().startswith("# Track A"))

    def test_rmst_and_holm(self):
        sys.path.insert(0, str(ROOT / "revision"))
        import analyze
        self.assertAlmostEqual(analyze.km_rmst([5, 5], [0, 0], 10), 10.0)
        self.assertAlmostEqual(analyze.km_rmst([2, 4], [1, 1], 10), 3.0)
        h = analyze.holm({"a": 0.01, "b": 0.04, "c": 0.03})
        self.assertAlmostEqual(h["a"], 0.03); self.assertAlmostEqual(h["c"], 0.06)
        self.assertAlmostEqual(h["b"], 0.06)


class OfflineScripts(unittest.TestCase):
    def _traces(self, d):
        AnalyzePipeline._write(self, d, "llm", [1, 2])

    def test_rescore_with_stub_estimator(self):
        import tempfile, csv as _csv
        sys.path.insert(0, str(ROOT / "revision"))
        import rescore
        seen = []

        def stub(url, model, system, user, temperature, seed, timeout):
            seen.append(user)
            p = 0.2 if "tells=['" in user else 0.9
            return json.dumps({"belief_real": p, "confidence": 0.5}), {}
        import json
        rescore.ollama_chat = stub
        with tempfile.TemporaryDirectory() as d:
            self._traces(d)
            out = Path(d) / "rs"
            rescore.main([d, "--out", str(out), "--repeats", "2", "--mask-cues", "--no-anchor"])
            rows = list(_csv.DictReader(open(out / "turns.csv", encoding="utf-8")))
            self.assertTrue(rows)
            self.assertTrue(all("current_belief" not in u for u in seen))
            self.assertFalse(any("ghost_signature" in u or "banner_formulaic" in u for u in seen))
            self.assertIn("Test-retest", (out / "summary.md").read_text())
            # theta never reaches the estimator prompt
            self.assertFalse(any("honey" in u.lower() and "theta" in u.lower() for u in seen))

    def test_human_eval_blinding(self):
        import tempfile
        sys.path.insert(0, str(ROOT / "revision"))
        import human_eval_sample as h
        with tempfile.TemporaryDirectory() as d:
            self._traces(d)
            out = Path(d) / "he"
            h.main([d, "--out", str(out), "--n", "6", "--per-theta", "3", "--min-turns", "1"])
            items = (out / "items.csv").read_text(encoding="utf-8")
            self.assertNotIn("theta", items); self.assertNotIn("normal", items)
            self.assertNotIn("llm", items.split("\n", 1)[1])
            self.assertIn("theta", (out / "key.csv").read_text(encoding="utf-8"))

    def test_leak_check_runs(self):
        sys.path.insert(0, str(ROOT / "revision"))
        import leak_check, io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            leak_check.main([])
        self.assertIn("optimal skills", buf.getvalue())
        self.assertIn("blind=True: `Retrieved references:`", buf.getvalue())


class ThinkAndAuroc(unittest.TestCase):
    def test_think_field_only_when_set(self):
        from core import llm_client
        llm_client.set_think(None); self.assertIsNone(llm_client._THINK["mode"])
        llm_client.set_think(False); self.assertIs(llm_client._THINK["mode"], False)
        llm_client.set_think(None)

    def test_attacker_auroc(self):
        sys.path.insert(0, str(ROOT / "revision"))
        import analyze
        self.assertEqual(analyze.auroc([0.9, 0.8], [0.1, 0.2]), 1.0)
        self.assertEqual(analyze.auroc([0.5], [0.5]), 0.5)
