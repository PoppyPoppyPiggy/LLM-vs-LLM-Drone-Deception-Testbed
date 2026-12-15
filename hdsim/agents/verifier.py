"""Rule-based narrative verifier (no LLM): counts responses whose mission story disagrees with
what another honeydrone last told the attacker."""
from __future__ import annotations

from typing import Any, Dict, Iterable


def conflicts(defense_log: Iterable[Dict[str, Any]]) -> int:
    last: Dict[str, Any] = {}
    n = 0
    for e in sorted(defense_log, key=lambda e: e["t"]):
        m = e.get("mission")
        if m is None:
            continue
        if any(other != m for node, other in last.items() if node != e["node"]):
            n += 1
        last[e["node"]] = m
    return n
