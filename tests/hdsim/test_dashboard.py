import json
import tempfile
import unittest
from pathlib import Path

from hdsim.dashboard.__main__ import list_runs, read_events


class DashboardReadTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.root = Path(self.d.name)
        ev = self.root / "b1_x__y" / "events"
        ev.mkdir(parents=True)
        (ev / "s0.jsonl").write_text(json.dumps({"kind": "world", "t": 0}) + "\n" + '{"kind": "pla')

    def tearDown(self):
        self.d.cleanup()

    def test_lists_runs(self):
        r = list_runs(self.root)
        self.assertEqual([{k: v for k, v in x.items() if k != "mtime"} for x in r],
                         [{"cell": "b1_x__y", "seeds": [0], "done": {0: False}}])
        self.assertIsInstance(r[0]["mtime"], float)

    def test_reads_only_whole_lines_and_resumes(self):
        r = read_events(self.root, "b1_x__y", 0, 0)
        self.assertEqual([e["kind"] for e in r["events"]], ["world"])
        self.assertFalse(r["done"])
        p = self.root / "b1_x__y" / "events" / "s0.jsonl"
        p.write_text(p.read_text() + 'n", "t": 1}\n')
        r2 = read_events(self.root, "b1_x__y", 0, r["offset"])
        self.assertEqual([e["kind"] for e in r2["events"]], ["plan"])

    def test_rejects_unknown_cell(self):
        with self.assertRaises(KeyError):
            read_events(self.root, "../etc", 0, 0)
