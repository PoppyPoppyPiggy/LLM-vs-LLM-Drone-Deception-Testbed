"""Real model input and output: every LLM call of a run, as sent and as answered.

  python3 -m hdsim.eval.llm_io RESULTS_DIR [--cell REGEX] [--role attacker|defender] [--limit N] [--out io.md]

Reads <cell>/events/s*.jsonl (the live stream keeps each call's system prompt, user prompt and raw answer)
and writes them in order. A honeydrone call also shows what the protocol layer then sent (the "reply"
event: malformed or not, repairs). Each distinct system prompt is printed once and referred to by number.
Read-only; it runs no model.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional


def calls(root: Path, role: Optional[str] = None, cell: Optional[str] = None) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for p in sorted(Path(root).glob("*/events/s*.jsonl")):
        name = p.parent.parent.name
        if cell and not re.search(cell, name):
            continue
        pending: List[Dict[str, Any]] = []      # defender calls waiting for their reply event
        for line in p.read_text(errors="replace").splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("kind") == "llm":
                c = {"run": name, "seed": p.stem, "t": e.get("t"), "role": e.get("role"),
                     "subrole": e.get("subrole"), "system": e.get("system", ""), "user": e.get("user", ""),
                     "raw": e.get("raw", ""), "fallback": e.get("fallback"), "latency_ms": e.get("latency_ms"),
                     "prompt_tokens": e.get("prompt_tokens"), "completion_tokens": e.get("completion_tokens")}
                if c["role"] == "defender" and str(c["subrole"]).startswith("console"):
                    pending.append(c)
                if role is None or c["role"] == role:
                    out.append(c)
            elif e.get("kind") == "reply":
                sent = {k: v for k, v in e.items() if k not in ("kind",)}
                for c in pending:
                    c["sent"] = sent
                pending = []
    return out


def markdown(rows: List[Dict[str, Any]]) -> str:
    systems: Dict[str, int] = {}
    parts: List[str] = []
    for i, c in enumerate(rows, 1):
        sid = systems.get(c["system"])
        head = f"## {i}. {c['run']} {c['seed']} t={c['t']} s, {c['role']} / {c['subrole']}"
        if c.get("latency_ms") is not None:
            head += f", {c['latency_ms']} ms, tokens {c.get('prompt_tokens')} in / {c.get('completion_tokens')} out"
        parts.append(head)
        if sid is None:
            sid = systems[c["system"]] = len(systems) + 1
            parts.append(f"system prompt #{sid}:\n```\n{c['system']}\n```")
        else:
            parts.append(f"system prompt #{sid} (as above)")
        parts.append(f"input:\n```\n{c['user']}\n```")
        parts.append(f"raw output{' (not valid JSON)' if c.get('fallback') else ''}:\n```\n{c['raw']}\n```")
        if c.get("sent"):
            s = c["sent"]
            parts.append("sent on the wire: " + ", ".join(f"{k}={s[k]}" for k in
                         ("node", "command", "malformed", "story_break", "self_contradiction", "repairs",
                          "repaired", "latency_s") if k in s))
    return "\n\n".join(parts) + "\n"


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("results")
    ap.add_argument("--cell")
    ap.add_argument("--role", choices=("attacker", "defender"))
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    rows = calls(Path(a.results).expanduser(), a.role, a.cell)
    if a.limit:
        rows = rows[:a.limit]
    md = markdown(rows)
    if a.out:
        Path(a.out).write_text(md, encoding="utf-8")
        print(f"{len(rows)} calls -> {a.out}")
    else:
        sys.stdout.write(md)


if __name__ == "__main__":
    main(sys.argv[1:])
