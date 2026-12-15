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
        self.assertEqual(len(names), 29)                      # block 4 waits for the gate
        self.assertIn("b1_A1-7b_D7", names)
        self.assertIn("b1_A1-7b_D7", buf.getvalue())
        allc = runner.main([str(SPEC), "--dry-run", "--after-gate"])
        self.assertEqual(len(allc), 37)
        sub = runner.main([str(SPEC), "--dry-run", "--cells", "^b3_"])
        self.assertEqual(len(sub), 6)

    def test_spec_hash_in_trace(self):
        with tempfile.TemporaryDirectory() as d:
            runner.main([str(SPEC), "--cells", "^b1_A1-7b_D7$", "--seeds", "0", "--out", d,
                         "--set", "window_s=120"])
            cell = Path(d) / "b1_A1-7b_D7"
            tr = json.loads((cell / "traces/s0.json").read_text())
            self.assertEqual(tr["config_sha256"], hashlib.sha256(SPEC.read_bytes()).hexdigest())
            self.assertEqual(tr["cell"], "b1_A1-7b_D7")
            self.assertTrue((cell / "metrics.csv").exists())
            self.assertTrue((cell / "config_used.yaml").exists())
            self.assertIn("window_s: 120", (cell / "config_used.yaml").read_text())
            self.assertTrue((cell / "llm_io.jsonl").exists())

    def test_resume_skips_done_cell(self):
        with tempfile.TemporaryDirectory() as d:
            args = [str(SPEC), "--cells", "^b1_A1-7b_D4$", "--seeds", "0-1", "--out", d, "--set", "window_s=60"]
            runner.main(args)
            p = Path(d) / "b1_A1-7b_D4/traces/s0.json"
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
