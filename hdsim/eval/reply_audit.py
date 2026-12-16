"""Why honeydrone replies are malformed: classify every written reply the defender model returned.

  python3 -m hdsim.eval.reply_audit RESULTS_DIR [--examples 3]

Reads <cell>/events/s*.jsonl (the live stream keeps each model call's prompt and raw answer) and sorts
each defender console answer into: not_json, no_reply_field, object_not_text (the model nested the
message as JSON instead of text), prose (text with no protocol message), wrong_message (a protocol
message, not the one the command expects) or ok. Read-only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Optional

from hdsim.console import parse_command, response_wellformed

_MSG = re.compile(r"^[A-Z][A-Z0-9_]+ ?\{", re.M)


def classify(raw: str, command: str) -> str:
    try:
        r = json.loads(raw)
    except (ValueError, TypeError):
        return "not_json"
    if not isinstance(r, dict):
        return "not_json"
    c = parse_command(command)
    if r.get("messages") is not None:
        from hdsim.agents.defender import _reply_text
        return "ok" if response_wellformed(c, _reply_text(r)) else "wrong_message"
    body = r.get("text", r.get("response"))
    if body is None:
        return "no_reply_field"
    if isinstance(body, (dict, list)) and not all(isinstance(x, str) for x in (body if isinstance(body, list) else [0])):
        return "object_not_text"
    text = "\n".join(body) if isinstance(body, list) else str(body)
    if response_wellformed(c, text):
        return "ok"
    if c.surface in ("mavlink", "radio") and not _MSG.search(text):
        return "prose"
    return "wrong_message"


def _command(user: str) -> Optional[str]:
    m = re.search(r"command received: (.+)", user or "")
    return m.group(1).strip() if m else None


def audit(root: Path, examples: int = 3) -> Dict[str, Any]:
    counts: Counter = Counter()
    ex: Dict[str, list] = {}
    for p in sorted(Path(root).glob("*/events/s*.jsonl")):
        for line in p.read_text(errors="replace").splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("kind") != "llm" or e.get("role") != "defender" or e.get("subrole") != "console":
                continue
            cmd = _command(e.get("user", ""))
            if not cmd:
                continue
            k = classify(e.get("raw", ""), cmd)
            counts[k] += 1
            if k != "ok" and len(ex.setdefault(k, [])) < examples:
                ex[k].append({"run": p.parent.parent.name, "command": cmd, "raw": str(e.get("raw", ""))[:400]})
    return {"total": sum(counts.values()), "counts": dict(sorted(counts.items())), "examples": ex}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("results")
    ap.add_argument("--examples", type=int, default=3)
    a = ap.parse_args(argv)
    out = audit(Path(a.results).expanduser(), a.examples)
    print(json.dumps(out, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1:])
