import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import hdsim.run as runner
from tests.hdsim.fakes import FakeLLM

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "experiments/hd_main.yaml"


class RunnerTest(unittest.TestCase):
    def setUp(self):
        runner.LLMClient = lambda url=None: FakeLLM()

    def test_dry_run_lists_cells(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            cells = runner.main([str(SPEC), "--dry-run"])
        names = [c["name"] for c in cells]
        self.assertEqual(len(names), 36)                      # block 4 waits for the gate
        self.assertIn("b1_single-llm-7b__swarm-planner", names)
        self.assertIn("b1_single-llm-7b__swarm-planner", buf.getvalue())
        allc = runner.main([str(SPEC), "--dry-run", "--after-gate"])
        self.assertEqual(len(allc), 46)
        sub = runner.main([str(SPEC), "--dry-run", "--cells", "^b3_"])
        self.assertEqual(len(sub), 9)

    def test_spec_hash_in_trace(self):
        with tempfile.TemporaryDirectory() as d:
            runner.main([str(SPEC), "--cells", "^b1_single-llm-7b__swarm-planner$", "--seeds", "0", "--out", d,
                         "--set", "window_s=120"])
            cell = Path(d) / "b1_single-llm-7b__swarm-planner"
            tr = json.loads((cell / "traces/s0.json").read_text())
            self.assertEqual(tr["config_sha256"], hashlib.sha256(SPEC.read_bytes()).hexdigest())
            self.assertEqual(tr["cell"], "b1_single-llm-7b__swarm-planner")
            self.assertTrue((cell / "metrics.csv").exists())
            self.assertTrue((cell / "config_used.yaml").exists())
            self.assertIn("window_s: 120", (cell / "config_used.yaml").read_text())
            self.assertTrue((cell / "llm_io.jsonl").exists())
            ev = [json.loads(x) for x in (cell / "events/s0.jsonl").read_text().splitlines()]
            self.assertEqual((ev[0]["kind"], ev[-1]["kind"]), ("world", "end"))

    def test_resume_skips_done_cell(self):
        with tempfile.TemporaryDirectory() as d:
            args = [str(SPEC), "--cells", "^b1_single-llm-7b__rule$", "--seeds", "0-1", "--out", d, "--set", "window_s=60"]
            runner.main(args)
            p = Path(d) / "b1_single-llm-7b__rule/traces/s0.json"
            mtime = p.stat().st_mtime_ns
            buf = io.StringIO()
            with redirect_stdout(buf):
                runner.main(args)
            self.assertEqual(p.stat().st_mtime_ns, mtime)
            self.assertIn("skip", buf.getvalue())

    def test_seed_parser(self):
        self.assertEqual(runner.parse_seeds("0-3,7"), [0, 1, 2, 3, 7])


if __name__ == "__main__":
    unittest.main()


class LabelTest(unittest.TestCase):
    def test_every_cell_has_a_readable_name(self):
        import re
        import yaml
        from hdsim.labels import describe
        spec = yaml.safe_load(SPEC.read_text())
        for c in spec["cells"]:
            self.assertNotRegex(c["name"], r"_D\d|_A\d")
            self.assertIn("attacker:", describe(c))


class TagTest(unittest.TestCase):
    def test_tag_names_a_separate_result_folder(self):
        spec = {"defaults": {"window_s": 1}, "cells": [{"name": "b3_x__y", "attacker": "a", "defender": "d"}]}
        cfg = runner.cell_config(spec, spec["cells"][0], {}, "sha", tag="live-1216-0119")
        self.assertEqual(cfg["cell"], "b3_x__y__live-1216-0119")
        self.assertEqual(cfg["spec_cell"], "b3_x__y")

    def test_no_tag_keeps_the_spec_name(self):
        spec = {"defaults": {}, "cells": [{"name": "b3_x__y", "attacker": "a", "defender": "d"}]}
        self.assertEqual(runner.cell_config(spec, spec["cells"][0], {}, "sha")["cell"], "b3_x__y")


class DeceptionSpecTest(unittest.TestCase):
    def test_cells_carry_the_technique_factors(self):
        import yaml
        from hdsim.run import cell_config, select_cells
        spec = yaml.safe_load(open("experiments/hd_deception.yaml"))
        cells = {c["name"]: c for c in select_cells(spec, None, False)}
        cfg = cell_config(spec, cells["dt3_persona-memory-repair"], {}, "x")
        self.assertEqual((cfg["persona_memory"], cfg["repair"], cfg["io"], cfg["rag_k"]), (True, 1, "wire", 0))
        self.assertFalse(cell_config(spec, cells["dt1_llm-persona"], {}, "x")["persona_memory"])

    def test_main_spec_offers_the_whole_catalog(self):
        import yaml
        self.assertEqual(yaml.safe_load(open("experiments/hd_main.yaml"))["defaults"]["rag_k"], 0)


class ReuseTest(unittest.TestCase):
    """Review C4: an existing trace was reused without checking which spec made it."""

    def test_trace_from_another_spec_is_refused(self):
        import json, tempfile
        from pathlib import Path
        p = Path(tempfile.mkdtemp()) / "s0.json"
        p.write_text(json.dumps({"config_sha256": "old"}))
        self.assertTrue(runner.reusable(p, "old"))
        with self.assertRaises(RuntimeError):
            runner.reusable(p, "new")
