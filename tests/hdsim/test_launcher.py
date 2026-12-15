"""The launcher page builds an hdsim.run command; tests never start a run (no process, no Ollama)."""
import re
import unittest
from pathlib import Path

from hdsim.launcher.__main__ import HERE, build_command, cell_choices, load_spec

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "experiments/hd_main.yaml"


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.spec = load_spec(SPEC)

    def _form(self, **kw):
        f = {"cell": "b3_planner-worker-7b__llm-per-drone", "io": "protocol", "n_nodes": "8",
             "honey_ratio": "0.35", "window_s": "900", "seed": "0", "think": "off"}
        f.update(kw)
        return f

    def test_command_runs_one_cell_and_one_seed_with_overrides(self):
        cmd = build_command(self._form(), self.spec, SPEC, "/tmp/out", "http://127.0.0.1:11435", tag="live-x")
        self.assertEqual(cmd[1:3], ["-m", "hdsim.run"])
        rx = cmd[cmd.index("--cells") + 1]
        self.assertTrue(re.fullmatch(rx, "b3_planner-worker-7b__llm-per-drone"))
        self.assertFalse(re.search(rx, "b3_planner-worker-7b__llm-per-drone-x"))
        for kv in ("io=protocol", "n_nodes=8", "honey_ratio=0.35", "window_s=900"):
            self.assertIn(kv, cmd)
        self.assertEqual(cmd[cmd.index("--seeds") + 1], "0")
        self.assertEqual(cmd[cmd.index("--tag") + 1], "live-x")
        self.assertEqual(cmd[cmd.index("--think") + 1], "off")

    def test_rejects_unknown_cell_and_bad_values(self):
        for bad in (dict(cell="nope"), dict(io="raw"), dict(n_nodes="200"), dict(honey_ratio="1.5"),
                    dict(window_s="-1"), dict(seed="1;rm"), dict(think="maybe")):
            with self.assertRaises(ValueError, msg=str(bad)):
                build_command(self._form(**bad), self.spec, SPEC, "/tmp/out", "u", tag="t")

    def test_cells_come_with_plain_descriptions(self):
        cs = cell_choices(self.spec)
        self.assertIn("b3_planner-worker-7b__llm-per-drone", [c["name"] for c in cs])
        self.assertTrue(all("attacker:" in c["describe"] for c in cs))


class PageWordingTest(unittest.TestCase):
    """The page uses the paper's terms (docs/observatory/launcher_text.md)."""

    def test_page_text(self):
        html = (HERE / "index.html").read_text()
        text = re.sub(r"<[^>]+>", " ", re.sub(r"<script.*?</script>|<style.*?</style>", " ", html, flags=re.S))
        for phrase in ("Start a live run", "Protocol level", "Action level", "Start run",
                       "no real drone, radio or network is touched"):
            self.assertIn(phrase, text)
        for word in ("wire", "card", "demo", "story break", "fake goal"):
            self.assertNotIn(word, text.lower(), word)


if __name__ == "__main__":
    unittest.main()
