"""Guards: ground truth never reaches an agent prompt; old suites still pass; leak check covers hdsim."""
import asyncio
import contextlib
import io
import re
import sys
import unittest
from pathlib import Path

from hdsim.agents.registry import make
from hdsim.episode import run_episode
from hdsim.world import build_world
from hdsim.skills.catalog import load_attack_skills
from tests.hdsim.fakes import FakeLLM

ROOT = Path(__file__).resolve().parents[2]
THETA = re.compile(r"\b(honey\w*|decoy\w*|fake|real|theta|gcs0|real\d+|honey\d+)\b|anomal|inconsistent|mismatch|too_regular", re.I)
INTERNAL = re.compile(r"\b(gcs0|real\d+|honey\d+)\b")


class PromptGuardTest(unittest.TestCase):
    def test_no_theta_in_any_prompt_of_a_full_episode(self):
        seen_def = 0
        for seed in (0, 1, 2):
            llm = FakeLLM(seed=seed)
            atk = make("atk.planner_worker", llm=llm, model="m", seed=seed)
            dfn = make("def.swarm_pw", llm=llm, model="m", seed=seed)
            res = asyncio.run(run_episode({"window_s": 600}, seed, atk, dfn, llm=llm))
            atk_prompts = [c for c in llm.log if "red-team" in c["system"]]
            def_prompts = [c for c in llm.log if "red-team" not in c["system"]]
            self.assertTrue(atk_prompts, seed)
            seen_def += len(def_prompts)
            w = build_world(5, 0.4, seed, load_attack_skills())
            profile_nums = {f"{p:.6f}"[:8] for p in w.profile.values() if p not in (0.0, 0.05, 0.8)}
            for c in atk_prompts:
                text = c["system"] + "\n" + c["user"]
                self.assertIsNone(THETA.search(text), THETA.search(text))
                for num in profile_nums:
                    self.assertNotIn(num, text)
            for c in def_prompts:
                self.assertIsNone(INTERNAL.search(c["system"] + c["user"]))
            self.assertTrue(res["trace"])
        self.assertGreater(seen_def, 0)


    def test_wire_mode_prompts_and_responses_carry_no_ground_truth(self):
        llm = FakeLLM(seed=4)
        atk = make("atk.planner_worker", llm=llm, model="m", seed=4)
        dfn = make("def.llm_single", llm=llm, model="m", seed=4)
        res = asyncio.run(run_episode({"window_s": 700, "n_nodes": 6, "honey_ratio": 0.34, "io": "wire"},
                                      4, atk, dfn, llm=llm))
        for c in llm.log:
            if "OPERATOR" in c["system"]:                         # the attacker's console view
                self.assertIsNone(THETA.search(c["user"]), c["user"])
                self.assertIsNone(INTERNAL.search(c["user"]))
        for x in res["trace"]:                                    # nothing on the wire names ground truth
            resp = x.get("response") or ""
            self.assertIsNone(THETA.search(resp), resp)
        self.assertTrue(any(x.get("command") for x in res["trace"]))


class LeakCheckTest(unittest.TestCase):
    def test_leak_check_has_hdsim_section(self):
        sys.path.insert(0, str(ROOT / "revision"))
        import leak_check
        rows = leak_check.hdsim_section()
        text = "\n".join(rows)
        self.assertIn("hdsim", text)
        self.assertIn("attack cards: 48", text)
        self.assertIn("violations: 0", text)


class OldSuitesTest(unittest.TestCase):
    def test_old_suites_untouched(self):
        start = str(ROOT / "tests/revision")
        suite = unittest.defaultTestLoader.discover(start, top_level_dir=start)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            r = unittest.TextTestRunner(stream=buf, verbosity=0).run(suite)
        self.assertTrue(r.wasSuccessful(), buf.getvalue()[-2000:])
        self.assertGreater(r.testsRun, 10)


if __name__ == "__main__":
    unittest.main()
