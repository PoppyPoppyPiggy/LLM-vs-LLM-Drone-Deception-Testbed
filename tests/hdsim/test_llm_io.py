"""Real model input/output: every LLM call's prompt and raw answer from a run's event stream, side by side
with what the protocol layer then sent (for honeydrone replies)."""
import json
import tempfile
import unittest
from pathlib import Path

from hdsim.eval import llm_io

EVENTS = [
    {"kind": "llm", "t": 10.0, "role": "attacker", "subrole": "console", "system": "SYS-A", "user": "U1",
     "raw": '{"command": "mav HEARTBEAT"}', "fallback": False, "latency_ms": 900, "prompt_tokens": 50,
     "completion_tokens": 9},
    {"kind": "llm", "t": 11.0, "role": "defender", "subrole": "console", "system": "SYS-D",
     "user": "command received: mav HEARTBEAT", "raw": '{"text": "{}"}', "fallback": False},
    {"kind": "llm", "t": 11.5, "role": "defender", "subrole": "console_repair", "system": "SYS-D",
     "user": "command received: mav HEARTBEAT\nyour previous answer was rejected", "raw": '{"messages": []}'},
    {"kind": "reply", "t": 12.0, "node": "d3", "command": "mav HEARTBEAT", "malformed": False, "repairs": 1,
     "repaired": True},
]


class LlmIoTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        ev = self.root / "cellA" / "events"
        ev.mkdir(parents=True)
        (ev / "s0.jsonl").write_text("\n".join(json.dumps(e) for e in EVENTS))

    def test_every_call_is_listed_with_prompt_and_raw_answer(self):
        calls = llm_io.calls(self.root)
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0]["user"], "U1")
        self.assertEqual(calls[0]["raw"], '{"command": "mav HEARTBEAT"}')

    def test_defender_calls_carry_what_was_sent(self):
        calls = llm_io.calls(self.root, role="defender")
        self.assertEqual([c["subrole"] for c in calls], ["console", "console_repair"])
        self.assertTrue(calls[-1]["sent"]["repaired"])

    def test_markdown_prints_each_system_prompt_once(self):
        md = llm_io.markdown(llm_io.calls(self.root))
        self.assertEqual(md.count("SYS-D"), 1)
        self.assertIn("U1", md)


if __name__ == "__main__":
    unittest.main()
