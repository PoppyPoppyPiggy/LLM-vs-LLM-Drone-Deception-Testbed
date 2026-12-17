"""What the attacker's own radio observes in twin cells (spec section 4 item 5), in the emulator's wire format.

scan: the swarm's ad hoc network as the attacker's radio hears it (strongest member's received power, from the
twin's radio model at the attacker's position). sniff: frames the attacker's host really overheard on the air,
MAVLink decoded from the bytes (pymavlink, imported lazily so CI needs nothing beyond the test dependency).
"""
from __future__ import annotations

from typing import Any, Dict, List

from hdsim.console import _kv


def render_scan(bss: List[Dict[str, Any]], ssid: str) -> str:
    if not bss:
        return "(no networks)"
    best = max(float(b["rssi_dbm"]) for b in bss)
    return "BSS " + _kv({"ssid": ssid, "signal": round(best, 1), "enc": "WPA2"})


def _decode(hexstr: str):
    """MAVLink messages found anywhere in a frame's bytes: (source sysid, target sysid or None, type)."""
    try:
        from pymavlink.dialects.v20 import ardupilotmega as m
    except ImportError:                                  # no decoder: the frame still counts as traffic
        return []
    try:
        data = bytes.fromhex(hexstr or "")
    except ValueError:
        return []
    out = []
    for start in range(len(data)):
        if data[start] not in (0xFD, 0xFE):
            continue
        mav = m.MAVLink(None)
        mav.robust_parsing = True
        try:
            msgs = mav.parse_buffer(data[start:]) or []
        except Exception:
            continue
        for msg in msgs:
            if msg.get_type() == "BAD_DATA":
                continue
            out.append((msg.get_srcSystem(), getattr(msg, "target_system", None), msg.get_type()))
        if out:
            break
    return out


def render_sniff(frames: List[Dict[str, Any]]) -> str:
    src, dst, names = set(), set(), []
    for f in frames:
        for s, d, name in _decode(f.get("hex", "")):
            src.add(s)
            if d:
                dst.add(d)
            if name not in names:
                names.append(name)
    return ("TRAFFIC " + _kv({"frames": len(frames), "proto": "mavlink", "from": sorted(src), "to": sorted(dst)})
            + "\nMSGS " + _kv({"sent": "[" + ", ".join(names) + "]"}))
