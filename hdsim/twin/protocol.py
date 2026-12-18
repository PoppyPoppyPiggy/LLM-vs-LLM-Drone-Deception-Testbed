"""Gateway protocol between hdsim and the network twin: one JSON object per line.

Requests (hdsim -> twin) and answers (twin -> hdsim) are whitelisted field by field. A probe or reply request
names endpoints, a size and a kind; there is deliberately no field that could carry a command, so nothing an
attacker writes can leave the twin toward a container (spec section 2).
"""
from __future__ import annotations

import json
from typing import Any, Dict

KINDS = ("mavlink", "shell", "http", "radio")

# op -> (required fields, optional fields)
REQUESTS = {
    "probe": ({"id", "src", "dst", "bytes", "kind"}, {"t"}),
    "reply": ({"id", "src", "dst", "bytes", "kind"}, {"t"}),
    "scan": ({"id", "node"}, {"t"}),
    "sniff": ({"id", "node", "since_s"}, {"t"}),
    "health": ({"id"}, set()),
    # live positions (lat deg, lon deg, alt m AMSL) for the twin's mobility: drones from the mirror, the
    # simulated attacker from hdsim (spec 4a item 3)
    "positions": ({"id", "t", "nodes"}, set()),
}
ANSWERS = {
    "delivered": ({"id", "delay_s", "hops", "lost"}, set()),
    "arrived": ({"id", "delay_s", "hops", "lost"}, set()),
    "bss": ({"id", "bss"}, set()),
    "frames": ({"id", "frames"}, set()),
    # rt_lag_*: event lateness over every event since this connection (the episode): p99, max, events over the
    # 5 ms bound, and how many events were measured
    "health": ({"id", "ok"}, {"reason", "rt_lag_p99_ms", "rt_lag_max_ms", "rt_lag_over_bound", "rt_lag_events",
                              "mirror_age_s"}),
    "ok": ({"id"}, set()),
}


def _check(m: Dict[str, Any], table: Dict[str, Any]) -> Dict[str, Any]:
    op = m.get("op")
    if op not in table:
        raise ValueError(f"unknown op {op!r}")
    req, opt = table[op]
    keys = set(m) - {"op"}
    if req - keys:
        raise ValueError(f"{op}: missing {sorted(req - keys)}")
    if keys - req - opt:
        raise ValueError(f"{op}: field not allowed {sorted(keys - req - opt)}")
    if "kind" in m and m["kind"] not in KINDS:
        raise ValueError(f"{op}: kind {m['kind']!r}")
    if "bytes" in m and (not isinstance(m["bytes"], int) or not 0 < m["bytes"] <= 65535):
        raise ValueError(f"{op}: bytes {m['bytes']!r}")
    if "nodes" in m:
        nodes = m["nodes"]
        if not isinstance(nodes, dict) or not all(
                isinstance(k, str) and k and isinstance(v, list) and len(v) == 3
                and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v)
                for k, v in nodes.items()):
            raise ValueError(f"{op}: nodes must map names to [lat, lon, alt]")
    return m


def encode(m: Dict[str, Any]) -> str:
    """A request as one line; refuses anything outside the whitelist."""
    return json.dumps(_check(dict(m), REQUESTS), sort_keys=True) + "\n"


def decode(line: str) -> Dict[str, Any]:
    """An answer from the twin; refuses anything outside the whitelist."""
    return _check(json.loads(line), ANSWERS)


# protocol framing around the text, so the twin carries a packet of the size the real exchange would have
_OVERHEAD = {"mavlink": 12, "shell": 52, "http": 140, "radio": 36}


def wire_bytes(kind: str, text: str) -> int:
    return max(8, min(65535, _OVERHEAD.get(kind, 40) + len(str(text).encode())))


def kind_of(command_tool: str) -> str:
    """Twin kind for a parsed command's tool (console grammar: wifi/mav/sh/http)."""
    t = (command_tool or "").lower()
    return {"mav": "mavlink", "mavlink": "mavlink", "sh": "shell", "shell": "shell", "ssh": "shell",
            "http": "http"}.get(t, "radio")
