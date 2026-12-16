import json
import tempfile
import unittest
from pathlib import Path

from hdsim.eval.reply_audit import audit, classify


def llm(raw, cmd="mav SYSTEM_TIME"):
    return {"kind": "llm", "role": "defender", "subrole": "console", "user": f"command received: {cmd}\n", "raw": raw}


class ClassifyTest(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual(classify("{", "mav SYSTEM_TIME"), "not_json")
        self.assertEqual(classify('{"note": "x"}', "mav SYSTEM_TIME"), "no_reply_field")
        self.assertEqual(classify('{"response": {"SYSTEM_TIME": {"a": 1}}}', "mav SYSTEM_TIME"), "object_not_text")
        self.assertEqual(classify('{"response": "HEARTBEAT {a: 1}"}', "mav SYSTEM_TIME"), "wrong_message")
        self.assertEqual(classify('{"response": "SYSTEM_TIME {a: 1}"}', "mav SYSTEM_TIME"), "ok")
        self.assertEqual(classify('{"messages": [{"name": "SYSTEM_TIME", "fields": {"a": 1}}]}', "mav SYSTEM_TIME"), "ok")
        self.assertEqual(classify('{"response": "I am a drone"}', "mav SYSTEM_TIME"), "prose")


class AuditTest(unittest.TestCase):
    def test_counts_over_a_results_folder(self):
        with tempfile.TemporaryDirectory() as d:
            ev = Path(d) / "cell" / "events"
            ev.mkdir(parents=True)
            rows = [llm("{"), llm('{"response": "SYSTEM_TIME {a: 1}"}'), {"kind": "plan"}]
            (ev / "s0.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
            out = audit(Path(d), examples=1)
            self.assertEqual(out["total"], 2)
            self.assertEqual(out["counts"], {"not_json": 1, "ok": 1})
            self.assertEqual(len(out["examples"]["not_json"]), 1)
