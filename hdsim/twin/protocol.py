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
    # frames: a MAVLink reply's per-message frame sizes, sent back to back (sizes only, like bytes)
    "reply": ({"id", "src", "dst", "bytes", "kind"}, {"t", "frames"}),
    "scan": ({"id", "node"}, {"t"}),
    "sniff": ({"id", "node", "since_s"}, {"t"}),
    "health": ({"id"}, set()),
    # live positions (lat deg, lon deg, alt m AMSL) for the twin's mobility: drones from the mirror, the
    # simulated attacker from hdsim (spec 4a item 3)
    "positions": ({"id", "t", "nodes"}, set()),
}
ANSWERS = {
    "delivered": ({"id", "delay_s", "hops", "lost"}, set()),
    # lost_frames: indices of the reply's frames that did not arrive (lost is true only when none arrived)
    "arrived": ({"id", "delay_s", "hops", "lost"}, {"lost_frames"}),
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
    for key in {"reply": ("frames",), "arrived": ("lost_frames",)}.get(op, ()):
        if key in m:
            v = m[key]
            lo = 1 if key == "frames" else 0
            if not isinstance(v, list) or (key == "frames" and not v) or len(v) > 4096 or not all(
                    isinstance(x, int) and not isinstance(x, bool) and lo <= x <= 65535 for x in v):
                raise ValueError(f"{op}: {key} must be a list of sizes/indices")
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


# MAVLink v2 frame = 10 B header + 2 B checksum + payload (unsigned link, as on the DVD swarm). Payload sizes
# (with extensions) of the messages the console and responder use, from pymavlink 2.4.50 ardupilotmega v2.0.
MAV_FRAME_OVERHEAD = 12
MAV_PAYLOAD = {
    "HEARTBEAT": 9, "SYS_STATUS": 43, "SYSTEM_TIME": 12, "PARAM_VALUE": 25, "PARAM_SET": 23,
    "PARAM_REQUEST_LIST": 2, "PARAM_REQUEST_READ": 20, "GPS_RAW_INT": 52, "GPS_STATUS": 101, "ATTITUDE": 28,
    "GLOBAL_POSITION_INT": 28, "LOCAL_POSITION_NED": 28, "VFR_HUD": 20, "RAW_IMU": 29, "SCALED_PRESSURE": 16,
    "RC_CHANNELS": 42, "SERVO_OUTPUT_RAW": 37, "NAV_CONTROLLER_OUTPUT": 26, "EKF_STATUS_REPORT": 26,
    "VIBRATION": 32, "POWER_STATUS": 6, "MEMINFO": 8, "BATTERY_STATUS": 54, "RADIO_STATUS": 9,
    "HOME_POSITION": 60, "SET_HOME_POSITION": 61, "EXTENDED_SYS_STATE": 2, "STATUSTEXT": 54,
    "AUTOPILOT_VERSION": 78, "COMMAND_LONG": 33, "COMMAND_INT": 35, "COMMAND_ACK": 10, "SET_MODE": 6,
    "REQUEST_DATA_STREAM": 6, "MISSION_REQUEST_LIST": 3, "MISSION_COUNT": 5, "MISSION_REQUEST_INT": 5,
    "MISSION_ITEM": 38, "MISSION_ITEM_INT": 38, "MISSION_CURRENT": 6, "MISSION_ACK": 4, "MISSION_CLEAR_ALL": 3,
    "MISSION_WRITE_PARTIAL_LIST": 7, "TIMESYNC": 16, "PING": 14, "MANUAL_CONTROL": 30,
    "SET_POSITION_TARGET_GLOBAL_INT": 53, "LOG_REQUEST_LIST": 6, "LOG_ENTRY": 14, "SERIAL_CONTROL": 79,
    "SETUP_SIGNING": 42, "FILE_TRANSFER_PROTOCOL": 254,
}


def _message_lines(text: str):
    """Message lines of a MAVLink exchange: a console command (`mav <verb> ...`) is one message named by its verb;
    a reply has one message per non-empty line, named by its first word."""
    lines = [ln for ln in str(text).splitlines() if ln.strip()]
    if len(lines) == 1 and lines[0].split()[0].lower() in ("mav", "mavlink") and len(lines[0].split()) > 1:
        return [(lines[0].split()[1].upper(), lines[0])]
    return [(ln.split()[0].upper(), ln) for ln in lines]


def mavlink_frames(text: str):
    """Frame sizes of a MAVLink exchange, one per message (unknown messages: their text length, ≤255 B payload)."""
    out = [MAV_FRAME_OVERHEAD + MAV_PAYLOAD.get(name, min(255, len(line))) for name, line in _message_lines(text)]
    return out or [wire_bytes("mavlink", text)]


def drop_frames(text: str, lost) -> str:
    """The reply without the messages whose frames did not arrive."""
    lost = set(lost or ())
    if not lost:
        return text
    return "\n".join(ln for i, (_, ln) in enumerate(_message_lines(text)) if i not in lost)


def kind_of(command_tool: str) -> str:
    """Twin kind for a parsed command's tool (console grammar: wifi/mav/sh/http)."""
    t = (command_tool or "").lower()
    return {"mav": "mavlink", "mavlink": "mavlink", "sh": "shell", "shell": "shell", "ssh": "shell",
            "http": "http"}.get(t, "radio")
