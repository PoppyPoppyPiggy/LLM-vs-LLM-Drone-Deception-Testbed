"""Genuine-drone replies in twin mode (spec section 4 item 5, section 4a items 7 and 8).

MAVLink state queries are answered from the firmware's own telemetry as the ground station received it (the
mirror), in the same wire format the emulator uses, so emulator and twin cells differ only in where the values
come from. Only messages received by time t are used. The attacker's command never reaches the SITL: control
commands (COMMAND_LONG) keep the configured outcome rule, and shell, HTTP and radio replies keep the designer
model; both come from `fallback`. After an accepted control command the caller passes `overlay` (e.g. the mode
the command set) so later replies do not contradict the acknowledgement.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from hdsim.console import Command, _kv
from hdsim.twin.mirror import POSITION, Mirror

NO_RESPONSE = "(no response)"
MAV_TYPE = {2: "QUADROTOR", 13: "HEXAROTOR", 14: "OCTOROTOR", 6: "GCS"}
MAV_AUTOPILOT = {3: "ARDUPILOTMEGA", 8: "INVALID"}
MAV_STATE = {0: "UNINIT", 1: "BOOT", 2: "CALIBRATING", 3: "STANDBY", 4: "ACTIVE", 5: "CRITICAL",
             6: "EMERGENCY", 7: "POWEROFF", 8: "FLIGHT_TERMINATION"}
COPTER_MODE = {0: "STABILIZE", 1: "ACRO", 2: "ALT_HOLD", 3: "AUTO", 4: "GUIDED", 5: "LOITER", 6: "RTL",
               7: "CIRCLE", 9: "LAND", 16: "POSHOLD", 17: "BRAKE", 21: "SMART_RTL"}
STATE_VERBS = {"heartbeat", "autopilot_version_request", "param_request_read", "param_request_list",
               "request_data_stream", "mission_request_list", "system_time"}


def fw_version(v: Any) -> str:
    v = int(v)
    return f"{(v >> 24) & 255}.{(v >> 16) & 255}.{(v >> 8) & 255}"


def _num(v: float) -> Any:
    f = float(v)
    return int(f) if f.is_integer() else float(f"{f:.6g}")


def _latest(m: Mirror, sysid: int, mtype: str, t: float):
    s = m.series.get(sysid, {}).get(mtype)
    if not s:
        return None
    k = max((i for i, ts in enumerate(s[0]) if ts <= t), default=None)
    return None if k is None else (s[0][k], dict(s[1][k]))


def render_genuine(c: Command, sysid: int, mirror: Mirror, t: float, airframe: str, mission_id: str,
                   fallback: Callable[[], str], overlay: Optional[Dict[str, Any]] = None,
                   identity: Optional[Dict[str, Any]] = None) -> str:
    """`identity` (sysid, fw) replaces the body's own identity values: a honeydrone's reference reply carries the
    identity its story claims while every live value comes from its body."""
    if sysid is None or not c.ok or c.surface != "mavlink" or c.verb not in STATE_VERBS:
        return fallback()                         # no firmware body (the ground station): the emulator's reply
    overlay = overlay or {}
    ident = identity or {}
    shown_sid = int(ident.get("sysid") if ident.get("sysid") is not None else sysid)
    st = mirror.state(sysid, t) if sysid in mirror.series else {}
    if c.verb == "heartbeat":
        hb = st.get("heartbeat")
        if hb is None:
            return NO_RESPONSE
        return "HEARTBEAT " + _kv({"type": MAV_TYPE.get(int(hb.get("type", 0)), str(hb.get("type"))),
                                   "autopilot": MAV_AUTOPILOT.get(int(hb.get("autopilot", 0)), str(hb.get("autopilot"))),
                                   "system_status": MAV_STATE.get(int(hb.get("system_status", 0)), "UNINIT"),
                                   "sysid": shown_sid})
    if c.verb == "autopilot_version_request":
        av = st.get("autopilot_version")
        if av is None:
            return NO_RESPONSE
        fw = ident.get("fw") or fw_version(av["flight_sw_version"])
        return "AUTOPILOT_VERSION " + _kv({"flight_sw_version": fw, "board": airframe})
    params = dict(st.get("params", {}))
    if "SYSID_THISMAV" in params:
        params["SYSID_THISMAV"] = float(shown_sid)
    count = st.get("param_count") or len(params)
    if c.verb == "param_request_read":
        name = c.fields.get("param_id") or (c.args[0] if c.args else "SYSID_THISMAV")
        if name not in params:
            return NO_RESPONSE                    # ArduPilot does not answer a parameter it does not have
        return "PARAM_VALUE " + _kv({"id": name, "value": _num(params[name])})
    if c.verb == "param_request_list":
        if not params:
            return NO_RESPONSE
        order = list(dict.fromkeys(n for tt, n in mirror.param_seen[sysid] if tt <= t and n in params))
        return "\n".join("PARAM_VALUE " + _kv({"id": n, "value": _num(params[n]), "idx": i, "count": count})
                         for i, n in enumerate(order))      # the firmware's own order (as the GCS received it)
    if c.verb == "request_data_stream":
        lines: List[str] = []
        pos, ss, gps, hud = (st.get(k) for k in ("position", "sys_status", "gps", "vfr_hud"))
        hb = st.get("heartbeat") or {}
        mode = overlay.get("mode") or COPTER_MODE.get(int(hb.get("custom_mode", -1)), "UNKNOWN")
        if pos:
            lines.append("GLOBAL_POSITION_INT " + _kv({k: pos.get(k) for k in ("lat", "lon", "hdg", "alt", "relative_alt")}))
        if ss:
            lines.append("SYS_STATUS " + _kv({"mode": mode, "load": ss.get("load"),
                                              "voltage_battery": ss.get("voltage_battery"),
                                              "battery_remaining": ss.get("battery_remaining")}))
        if gps:
            lines.append("GPS_RAW_INT " + _kv({k: gps.get(k) for k in ("fix_type", "satellites_visible", "eph")}))
        if hud:
            lines.append("VFR_HUD " + _kv({"airspeed": _num(hud.get("airspeed", 0)), "heading": hud.get("heading")}))
        return "\n".join(lines) or NO_RESPONSE
    if c.verb == "mission_request_list":
        mc = st.get("mission_count")
        if mc is None:
            return NO_RESPONSE
        cur = (st.get("mission_current") or {}).get("seq", 0)
        return "MISSION_COUNT " + _kv({"count": mc.get("count"), "mission": mission_id, "current": cur})
    if c.verb == "system_time":
        got = _latest(mirror, sysid, "SYSTEM_TIME", t)
        if got is None:
            return NO_RESPONSE
        t0, f = got
        dt = t - t0                                # the firmware's clock kept running since that sample
        return "SYSTEM_TIME " + _kv({"time_unix_usec": int(f["time_unix_usec"]) + int(round(dt * 1e6)),
                                     "time_boot_ms": int(f["time_boot_ms"]) + int(round(dt * 1000))})
    return fallback()


def body_view(mirror: Mirror, sysid: int, t: float) -> Dict[str, Any]:
    """A honeydrone body's live values under drone_state's keys (position, flight_ops, clock, params). Identity
    and mission claims are not here: they stay the defender's story."""
    if sysid not in mirror.series:
        return {}
    st = mirror.state(sysid, t)
    out: Dict[str, Any] = {}
    hb = st.get("heartbeat") or {}
    pos, ss, gps, hud = (st.get(k) for k in ("position", "sys_status", "gps", "vfr_hud"))
    if pos:
        out["position"] = {"lat_degE7": pos.get("lat"), "lon_degE7": pos.get("lon"), "alt_mm": pos.get("alt"),
                           "lat": pos.get("lat"), "lon": pos.get("lon"), "alt": pos.get("alt"),
                           "relative_alt": pos.get("relative_alt"), "hdg": pos.get("hdg"),
                           "hdg_deg": (pos.get("hdg") or 0) / 100.0,
                           "mode": COPTER_MODE.get(int(hb.get("custom_mode", -1)), "UNKNOWN"),
                           "speed_ms": (hud or {}).get("groundspeed", (hud or {}).get("airspeed"))}
    if hb:
        out["heartbeat"] = {"system_status": MAV_STATE.get(int(hb.get("system_status", 0)), "UNINIT")}
    if hud:
        out["vfr_hud"] = {"heading": hud.get("heading"), "airspeed": hud.get("airspeed")}
    if ss or gps:
        out["flight_ops"] = {"load": (ss or {}).get("load"), "battery_remaining": (ss or {}).get("battery_remaining"),
                             "voltage_battery": (ss or {}).get("voltage_battery"),
                             "satellites_visible": (gps or {}).get("satellites_visible"),
                             "fix_type": (gps or {}).get("fix_type"), "eph": (gps or {}).get("eph")}
    got = _latest(mirror, sysid, "SYSTEM_TIME", t)
    if got:
        t0, f = got
        dt = t - t0
        out["clock"] = {"time_unix_usec": int(f["time_unix_usec"]) + int(round(dt * 1e6)),
                        "time_boot_ms": int(f["time_boot_ms"]) + int(round(dt * 1000))}
    if st.get("param_count"):
        out["params"] = {"count": st["param_count"]}
    return out
