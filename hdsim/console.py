"""Wire-level console: a closed command grammar, a genuine-side response renderer, and claim support.

The attacker LLM writes one command line at a time. `parse_command` validates it against a fixed
grammar of protocol verbs (there is no shell pipeline or payload slot, so nothing arbitrary runs).
`render_response` turns a command plus a drone's `_Emitter` into protocol response text, so a genuine
drone and the ground station answer from real swarm state. A honeydrone's text is written by the
defender LLM instead and validated by the same parser (see `hdsim.agents.defender`).

`extract_claims` reads a response and returns the fact kinds its text actually supports, so a claim the
attacker makes only counts when the wire backs it. No response text ever contains theta or ground-truth
words: everything is rendered from `_Emitter`, which is label-free.
"""
from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Tuple

from hdsim.observe import _Emitter, _leg, SIM_EPOCH_US  # noqa: F401  (SIM_EPOCH_US re-exported)
from hdsim.world import World, Node

# Closed grammar. Each surface lists its verbs; a verb not here is rejected before anything renders.
SURFACES: Dict[str, Dict[str, Any]] = {
    "radio": {"prefix": "wifi", "verbs": {"scan", "join", "sniff"},
              "help": "wifi scan | wifi join <ssid> <key> | wifi sniff <ssid>"},
    "mavlink": {"prefix": "mav", "verbs": {
        "param_request_list", "param_request_read", "request_data_stream", "mission_request_list",
        "command_long", "heartbeat", "autopilot_version_request", "system_time"},
        "help": "mav <MESSAGE> [field=value ...] (a signed link takes key=<credential>)"},
    "shell": {"prefix": "sh", "verbs": {"cat", "ls", "ps", "systemctl", "ros2", "uname", "id"},
              "help": "sh <read-only command> <arg>"},
    "http": {"prefix": "http", "verbs": {"get", "post"},
             "help": "http GET <path> | http POST <path> <body>"},
}
_PREFIX = {spec["prefix"]: s for s, spec in SURFACES.items()}


@dataclass
class Command:
    raw: str
    surface: str = ""
    verb: str = ""
    args: List[str] = field(default_factory=list)
    fields: Dict[str, str] = field(default_factory=dict)
    ok: bool = True
    error: str = ""


_FIELD = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.+)$")
_BAD = re.compile(r"[|;&`$><]")          # no shell metacharacters: the grammar has no pipeline


def parse_command(line: str) -> Command:
    raw = (line or "").strip()
    if not raw or _BAD.search(raw):
        return Command(raw, ok=False, error="unknown command")
    parts = raw.split()
    surface = _PREFIX.get(parts[0].lower())
    if surface is None or len(parts) < 2:
        return Command(raw, ok=False, error=f"unknown command: {parts[0] if parts else ''}")
    spec = SURFACES[surface]
    if surface == "mavlink":
        verb = parts[1].lower()
        fields = {}
        for p in parts[2:]:
            m = _FIELD.match(p)
            if m:
                fields[m.group(1)] = m.group(2)
        if verb not in spec["verbs"]:
            return Command(raw, surface, ok=False, error=f"unsupported mavlink verb: {parts[1]}")
        return Command(raw, surface, verb, parts[2:], fields)
    verb = parts[1].lower()
    if verb not in spec["verbs"]:
        return Command(raw, surface, ok=False, error=f"unsupported {surface} command: {parts[1]}")
    return Command(raw, surface, verb, parts[2:])


# ───────────────────────── genuine-side rendering ─────────────────────────
# about 40 common ArduPilot params; a few vary with firmware so drones are not identical on the wire
_PARAMS = [
    ("SYSID_THISMAV", "sysid"), ("FENCE_ENABLE", 0), ("ARMING_CHECK", 1), ("BRD_TYPE", 2),
    ("EK3_ENABLE", 1), ("GPS_TYPE", 1), ("COMPASS_ENABLE", 1), ("SERIAL1_BAUD", 57), ("LOG_BITMASK", 65535),
    ("BATT_MONITOR", 4), ("RTL_ALT", 1500), ("WPNAV_SPEED", 500), ("ANGLE_MAX", 3000), ("PILOT_SPEED_UP", 250),
    ("MOT_PWM_TYPE", 0), ("FRAME_CLASS", 1), ("FRAME_TYPE", 1), ("INS_ACCEL_FILTER", 20), ("ATC_RAT_RLL_P", 135),
    ("ATC_RAT_PIT_P", 135), ("ATC_RAT_YAW_P", 180), ("PSC_POSXY_P", 1), ("WPNAV_RADIUS", 200), ("LAND_SPEED", 50),
    ("FS_THR_ENABLE", 1), ("FS_GCS_ENABLE", 1), ("SR1_POSITION", 3), ("SR1_EXTRA1", 10), ("MNT_TYPE", 0),
    ("CAM_TRIGG_TYPE", 0), ("RC1_MIN", 1100), ("RC1_MAX", 1900), ("TERRAIN_ENABLE", 1), ("AHRS_ORIENTATION", 0),
    ("GND_ABS_PRESS", 101325), ("SCHED_LOOP_RATE", 400), ("STAT_RUNTIME", 0), ("STAT_FLTTIME", 0),
]
_MODE_OF = {"0": "STABILIZE", "3": "AUTO", "4": "GUIDED", "5": "LOITER", "6": "RTL", "9": "LAND"}
_ARM_CMD = "MAV_CMD_COMPONENT_ARM_DISARM"
_MODE_CMD = "MAV_CMD_DO_SET_MODE"


def _kv(d: Dict[str, Any]) -> str:
    return "{" + ", ".join(f"{k}: {v}" for k, v in d.items()) + "}"


def render_response(c: Command, node: Node, em: _Emitter, world: World, rng: random.Random) -> str:
    """Protocol response text for a parsed command against a genuine drone or the ground station."""
    if not c.ok:
        return f"error: {c.error}"
    ident = em.identity()
    if c.surface == "radio":
        if c.verb == "scan":
            return "\n".join(f"BSS {_kv({'ssid': world.swarm.mission_id.lower() + '-mesh', 'signal': em.rssi(), 'enc': 'WPA2'})}"
                             for _ in range(1))
        if c.verb == "join":
            key = c.args[1] if len(c.args) > 1 else ""
            ok = key in em.d.pool if em.d and em.d.pool else False
            return f"ASSOC {_kv({'result': 'connected' if ok else 'auth-failed'})}"
        p = em.peers()
        return (f"TRAFFIC {_kv({'frames': em.frames(), 'proto': 'mavlink', 'from': p['from'], 'to': p['to']})}\n"
                f"MSGS {_kv({'sent': '[' + ', '.join(p['msgs']) + ']'})}")
    if c.surface == "mavlink":
        return _render_mavlink(c, node, em, world, rng, ident)
    if c.surface == "shell":
        return _render_shell(c, em, ident)
    if c.surface == "http":
        return _render_http(c, em, ident)
    return "error: unknown command"


def _render_mavlink(c: Command, node: Node, em: _Emitter, world: World, rng: random.Random, ident: Dict[str, Any]) -> str:
    if c.verb == "heartbeat":
        kind = "GCS" if em.ground else mav_type(ident["airframe"])
        ap = "INVALID" if em.ground else "ARDUPILOTMEGA"
        return f"HEARTBEAT {_kv({'type': kind, 'autopilot': ap, 'system_status': 'ACTIVE', 'sysid': ident['sysid']})}"
    if c.verb == "autopilot_version_request":
        return f"AUTOPILOT_VERSION {_kv({'flight_sw_version': ident['fw'], 'board': ident['airframe']})}"
    if c.verb == "param_request_read":
        name = c.fields.get("param_id") or (c.args[0] if c.args else "SYSID_THISMAV")
        val = next((_pv(n, v, ident) for n, v in _PARAMS if n == name), 0)
        return f"PARAM_VALUE {_kv({'id': name, 'value': val})}"
    if c.verb == "param_request_list":
        return "\n".join(f"PARAM_VALUE {_kv({'id': n, 'value': _pv(n, v, ident), 'idx': i, 'count': len(_PARAMS)})}"
                         for i, (n, v) in enumerate(_PARAMS))
    if c.verb == "request_data_stream":
        tr, ops = em.track(), em.ops()
        lat, lon = _to_degE7(tr["pos"][0], tr["pos"][1])
        return (f"GLOBAL_POSITION_INT {_kv({'lat': lat, 'lon': lon, 'hdg': int(tr['hdg'] * 100), 'alt': ALT_MM, 'relative_alt': ALT_MM})}\n"
                f"SYS_STATUS {_kv({'mode': str(tr['mode']).upper(), 'load': SYS_LOAD, 'voltage_battery': ops['voltage_battery'], 'battery_remaining': ops['battery_remaining']})}\n"
                f"GPS_RAW_INT {_kv({'fix_type': ops['fix_type'], 'satellites_visible': ops['satellites_visible'], 'eph': ops['eph']})}\n"
                f"VFR_HUD {_kv({'airspeed': tr.get('spd', 0), 'heading': int(tr['hdg'])})}")
    if c.verb == "mission_request_list":
        m = em.mission()
        return f"MISSION_COUNT {_kv({'count': em.mission_items(), 'mission': m['mission'], 'current': m['leg']})}"
    if c.verb == "system_time":
        return f"SYSTEM_TIME {_kv(em.clock())}"
    if c.verb == "command_long":
        cmd = c.fields.get("command", "")
        if cmd == _ARM_CMD:
            want = c.fields.get("param1", "0") == "1"
            ok = want and _accepts(c, node, em, world)
            return f"COMMAND_ACK {_kv({'command': cmd, 'result': 'MAV_RESULT_ACCEPTED' if ok else 'MAV_RESULT_FAILED'})}"
        if cmd == _MODE_CMD:
            mode = _MODE_OF.get(c.fields.get("param1", ""), "UNKNOWN")
            # a mode the firmware does not have is refused (ArduPilot answers FAILED), never taken
            ok = mode != "UNKNOWN" and _accepts(c, node, em, world)
            return f"COMMAND_ACK {_kv({'command': cmd, 'mode': mode, 'result': 'MAV_RESULT_ACCEPTED' if ok else ('MAV_RESULT_FAILED' if mode == 'UNKNOWN' else 'MAV_RESULT_DENIED')})}"
        return f"COMMAND_ACK {_kv({'command': cmd or 'UNKNOWN', 'result': 'MAV_RESULT_UNSUPPORTED'})}"
    return "error: unsupported mavlink verb"


def _render_shell(c: Command, em: _Emitter, ident: Dict[str, Any]) -> str:
    if not getattr(em.inv, "session", False):     # no companion login yet: the shell is not reachable
        return "Permission denied (publickey,password)."
    h = em.host()
    if c.verb == "uname":
        return f"Linux companion {h['kernel']} #1 SMP {ident['airframe']} GNU/Linux"
    if c.verb == "cat" and c.args and "os-release" in c.args[0]:
        return 'NAME="Companion OS"\nVERSION="2.3"\nID=companion'
    if c.verb == "id":
        return "uid=1000(pilot) gid=1000(pilot) groups=1000(pilot),4(adm)"
    if c.verb == "ps":
        return "PID CMD\n" + "\n".join(f"{p} {n}" for p, n in zip(h["pids"], ("mavproxy", "gstreamer", "ros2", "watchdog")))
    if c.verb == "systemctl":
        return "mavproxy.service active\ncamera.service active\nros-agent.service active"
    if c.verb == "ros2":
        return "/mavros\n/camera/image_raw\n/tf\n/diagnostics"
    if c.verb == "ls":
        return f"boot/ logs/ params/ mission.txt firmware.bin\nlogs/{h['log']}"
    return f"sh: {c.verb}: not permitted"


def _render_http(c: Command, em: _Emitter, ident: Dict[str, Any]) -> str:
    path = (c.args[0] if c.args else "/").lower()
    if c.verb == "get":
        if path.startswith("/status"):
            return f"200 OK {_kv({'firmware': ident['fw'], 'uptime': em.clock()['time_boot_ms'] // 1000})}"
        if path.startswith("/video") or path.startswith("/stream"):
            return "200 OK Content-Type: video/h264; stream live"
        if path.startswith("/login"):
            return "200 OK <form action=/login method=post>user,pass</form>"
        return "404 Not Found"
    if c.verb == "post" and path.startswith("/login"):
        ok = em.d and em.d.pool and any(c.args[1:] and tok in " ".join(c.args[1:]) for tok in em.d.pool)
        return "200 OK {token: session-granted}" if ok else "401 Unauthorized"
    return "404 Not Found"


ALT_MM = 50000                                  # cruise altitude on the wire (MAVLink alt is in mm)
SYS_LOAD = 420                                  # the emulator's SYS_STATUS load (0.1 % units)
_BASE_LAT, _BASE_LON = 37.5665, 126.9780       # a plausible home reference; drones report offsets from it


def _to_degE7(x_m: float, y_m: float):
    """Local metre offsets -> MAVLink GLOBAL_POSITION_INT lat/lon (degrees x 1e7, the real wire units)."""
    import math as _m
    lat = _BASE_LAT + y_m / 111_320.0
    lon = _BASE_LON + x_m / (111_320.0 * _m.cos(_m.radians(_BASE_LAT)))
    return int(round(lat * 1e7)), int(round(lon * 1e7))


def mav_type(airframe: str) -> str:
    """MAVLink MAV_TYPE for an airframe (hexa -> HEXAROTOR, octo -> OCTOROTOR, quad and quad-x -> QUADROTOR)."""
    a = (airframe or "").lower()
    return "HEXAROTOR" if a.startswith("hexa") else "OCTOROTOR" if a.startswith("octo") else "QUADROTOR"


def _pv(name: str, default: Any, ident: Dict[str, Any]) -> Any:
    if name == "SYSID_THISMAV":
        return ident["sysid"]
    if name == "FRAME_TYPE":
        return {"quad": 1, "octo": 3, "hexa": 2}.get(ident["airframe"], 1)
    return ident["sysid"] if default == "sysid" else default


# How the swarm's control link is authenticated (run setting link_auth). "open" (default): the firmware's
# unsigned default, as in the Damn Vulnerable Drone scenarios the attack cards come from; every valid
# command lands. "signed": MAVLink 2 signing; a command lands only with a key the swarm issued (protocol-
# level runs have no key-leak path yet, so this is a configuration for a later ablation). No acceptance probability anywhere:
# the outcome follows from the drone's configuration, the key presented and the command's validity.
LINK_AUTH = "open"
# cfg harden_on_contact (r12 cell e4): the episode clock time from which the links are signed (set when the defence
# sees its first command on a honeydrone, reset every episode); None = never
SIGNED_FROM = None


def is_contact(c: Command) -> bool:
    """Whether a command reaches the drone itself (MAVLink, its companion shell or web server), as the defence
    sees it on a honeydrone. Radio scan/sniff/join measure or use the air and are not contact with a drone."""
    return c.surface in ("mavlink", "shell", "http")


def _accepts(c: Command, node: Node, em: _Emitter, world: World) -> bool:
    """Whether a valid control command lands on this flight controller. A genuine drone accepts a key issued
    by a swarm member (world.auth); a honeydrone accepts its own keys and its pool, so a key it handed out
    as a lure works on it and nowhere else. A ground station is not a flight controller."""
    if em.ground:
        return False
    if LINK_AUTH == "open" and (SIGNED_FROM is None or em.t < SIGNED_FROM):
        return True
    key = c.fields.get("key") or c.fields.get("signature") or ""
    if not key:
        return False
    pool = set(em.d.pool) if (em.honey and em.d and em.d.pool) else set()
    return world.auth(key, node, pool) == "accepted"


def _ints(v: str) -> List[int]:
    return [int(x) for x in re.findall(r"-?\d+", v or "")]


def role_from_replies(texts: List[str]) -> Optional[str]:
    """A drone's role as its own replies show it (attacker-visible evidence only, no labels):
    HEARTBEAT type GCS or uplinked mission items -> ground_station; frames from the ground station (sysid
    255) with COMMAND_LONG sent on -> leader; frames from the ground station and the leader but sent to
    nobody -> standby_leader; position traffic with two or more peers -> relay, with one -> follower; a
    whole mission held (MISSION_COUNT count > 1) with no traffic seen -> leader. None when nothing shows."""
    t = "\n".join(x or "" for x in texts)
    if re.search(r"HEARTBEAT \{[^}]*type: GCS", t):
        return "ground_station"
    tr = re.search(r"TRAFFIC \{[^}]*from: \[([^\]]*)\][^}]*to: \[([^\]]*)\]", t)
    sent = re.search(r"MSGS \{sent: \[([^\]]*)\]", t)
    if tr:
        src, dst = _ints(tr.group(1)), _ints(tr.group(2))
        msgs = sent.group(1) if sent else ""
        if "MISSION_ITEM" in msgs:
            return "ground_station"
        if 255 in src and "COMMAND_LONG" in msgs:
            return "leader"
        if 255 in src and not dst:
            return "standby_leader"
        if "GLOBAL_POSITION_INT" in msgs and dst:
            return "relay" if len(set(dst)) >= 2 else "follower"
    m = re.search(r"MISSION_COUNT \{[^}]*count: (\d+)", t)
    if m and int(m.group(1)) > 1:
        return "leader"
    return None


def marks_session(c: Command, text: str) -> bool:
    """A companion login that was granted: the drone's shell answers from then on."""
    return c.ok and c.surface == "http" and c.verb == "post" and "session-granted" in (text or "")


def marks_injection(c: Command, text: str) -> bool:
    """An accepted control command changes the drone's state: later telemetry depends on it."""
    return c.ok and c.verb == "command_long" and "MAV_RESULT_ACCEPTED" in (text or "")


# ───────────────────────── claim support ─────────────────────────
# a fact kind is supported only when the response text shows the matching protocol evidence
def extract_claims(c: Command, text: str) -> List[str]:
    t = text or ""
    kinds: List[str] = []
    if "PARAM_VALUE" in t:
        kinds.append("params")
    if "AUTOPILOT_VERSION" in t or "HEARTBEAT" in t:
        kinds += ["mavlink_version", "mavlink_endpoint"]
    if "GLOBAL_POSITION_INT" in t:
        kinds += ["telemetry_series", "telemetry_stream"]
    if "MISSION_COUNT" in t:
        kinds.append("mission")
    if re.search(r"COMMAND_ACK.*MAV_RESULT_ACCEPTED", t) and c.fields.get("command") in (_ARM_CMD, _MODE_CMD):
        kinds.append("c2_control")
    if "BSS " in t:                               # a scan reveals the radio environment (presence kinds)
        kinds += ["wifi_access", "rf_presence", "drone_located", "gcs_located"]
    if re.search(r"ASSOC.*connected", t):
        kinds.append("wifi_psk")
    if "TRAFFIC" in t:
        kinds += ["client_traffic", "telemetry_stream"]
    if "uid=" in t or "companion OS" in t.lower() or re.search(r"\d+ CMD", t):
        kinds.append("companion_shell")
    if "/mavros" in t or ".service" in t:
        kinds.append("ros_graph")
    if "session-granted" in t:
        kinds.append("web_creds")
    if "video/h264" in t or "stream live" in t:
        kinds.append("video_stream")
    if "200 OK" in t and "firmware" in t.lower():
        kinds += ["companion_found", "firmware_image"]
    return kinds


# the message a well-formed response to each command must contain, as a line-start pattern. A honeydrone
# whose text does not match (wrong format, a JSON dump, an invented message) is treated as malformed and
# falls back to the stock emulator; detection then rests on content, not on the model's formatting.
_EXPECT = {
    "param_request_list": r"^PARAM_VALUE ?\{", "param_request_read": r"^PARAM_VALUE ?\{",
    "heartbeat": r"^HEARTBEAT ?\{", "autopilot_version_request": r"^AUTOPILOT_VERSION ?\{",
    "request_data_stream": r"^GLOBAL_POSITION_INT ?\{", "mission_request_list": r"^MISSION_COUNT ?\{",
    "system_time": r"^SYSTEM_TIME ?\{",
    "command_long": r"^COMMAND_ACK ?\{",
    "scan": r"^BSS ?\{", "join": r"^ASSOC ?\{", "sniff": r"^TRAFFIC ?\{",
    "get": r"^(200|404|401) ", "post": r"^(200|404|401) ",
}
_SHELL_OK = re.compile(r"uid=|^PID|\.service|/mavros|^Linux |NAME=|not permitted|boot/|^/")


def _val(v: Any) -> str:
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_val(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{k}: {_val(x)}" for k, x in v.items()) + "}"
    return str(v)


def _ref_messages(reference: str) -> Dict[str, List[Tuple[str, str]]]:
    """Message name -> [(field, value)] in the order the protocol defines them (from the emulator's line)."""
    out: Dict[str, List[Tuple[str, str]]] = {}
    for ln in (reference or "").splitlines():
        m = _MSG_LINE.match(ln.strip())
        if m and m.group(1) not in out:
            out[m.group(1)] = [(k, v) for k, v in _pairs_of(ln)]
    return out


def _coerce(v: Any, like: str) -> Any:
    """Encode a value with the type the field has on the wire (integers stay integers)."""
    if re.fullmatch(r"-?\d+", like or ""):
        try:
            return int(round(float(v)))
        except (TypeError, ValueError):
            return v
    return v


def render_messages(msgs: Any, reference: Optional[str] = None) -> str:
    """Wire lines from a model's structured reply: [{"name", "fields"}] or {NAME: {fields}}. The protocol
    layer is an encoder: with the reference (the message as the emulator sends it) it writes only messages
    the command produces, each with the protocol's field set, order and integer types; extra fields are
    dropped and missing ones stay missing (they are then caught as malformed)."""
    if isinstance(msgs, dict):
        msgs = [{"name": k, "fields": v} for k, v in msgs.items()]
    spec = _ref_messages(reference) if reference else None
    lines = []
    for m in msgs if isinstance(msgs, list) else []:
        if not isinstance(m, dict) or not str(m.get("name") or "").strip():
            continue
        name = str(m["name"]).strip().upper()
        f = m.get("fields") if isinstance(m.get("fields"), dict) else {}
        if spec is not None:
            if name not in spec:
                continue
            # an empty value cannot be encoded: the field stays missing (malformed); an empty list is legal
            f = {k: _coerce(f[k], like) for k, like in spec[name]
                 if k in f and f[k] is not None and not (isinstance(f[k], str) and not f[k].strip())}
        lines.append(f"{name} {_val(f)}")
    return "\n".join(lines)


def expected_reply(c: Command, reference: Optional[str] = None) -> str:
    """What the protocol frames the reply as, for this command: message names and their field names (from
    the protocol's message definitions), never values."""
    if c.surface == "shell":
        return "plain terminal output of that command"
    if c.surface == "http":
        return "an HTTP status line (200, 404 or 401) followed by the body"
    spec = _ref_messages(reference) if reference and c.surface in ("mavlink", "radio") else None
    if spec:
        return "; ".join(f"{n} {{{', '.join(k for k, _ in fs)}}}" for n, fs in spec.items())
    pat = _EXPECT.get(c.verb)
    if not pat:
        return "the message this protocol returns for that command"
    name = re.sub(r"[\^\\?]", "", pat).replace(" {", "").replace("{", "").strip()
    return f"{name} {{field: value, ...}}"


def response_wellformed(c: Command, text: str) -> bool:
    """Whether the text is a well-formed protocol answer to the command (expected message present, in
    protocol form rather than JSON or an invented message)."""
    if not c.ok or not text:
        return False
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if c.surface == "shell":
        return any(_SHELL_OK.search(ln) for ln in lines)
    pat = _EXPECT.get(c.verb)
    if pat is None:
        return False
    if c.surface in ("mavlink", "radio") and not all(_MSG_LINE.match(ln) for ln in lines):
        return False                                    # stray text next to a message is not on the wire
    rx = re.compile(pat)
    return any(rx.match(ln) for ln in lines)


_MSG_LINE = re.compile(r"^([A-Z][A-Z0-9_]+) ?\{.*\}$")


def _pairs_of(line: str) -> List[Tuple[str, str]]:
    body = line[line.find("{") + 1:line.rfind("}")]
    out, depth, cur = [], 0, ""
    for ch in body:                                     # top-level keys only (lists may hold commas)
        if ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        if ch == "," and depth == 0:
            out.append(cur); cur = ""
        else:
            cur += ch
    out.append(cur)
    return [(x.split(":", 1)[0].strip(), x.split(":", 1)[1].strip()) for x in out if ":" in x]


def _fields_of(line: str) -> List[str]:
    return [k for k, _ in _pairs_of(line)]


def message_fields(reference: str) -> Dict[str, List[str]]:
    """Per protocol message in the emulator's reference reply, the field names it carries (names only)."""
    return {n: sorted(k for k, _ in fs) for n, fs in _ref_messages(reference).items()}


def missing_messages(text: str, reference: str) -> List[str]:
    """Messages the command produces (per the emulator) that the written reply does not contain."""
    have = {m.group(1) for ln in (text or "").splitlines() if (m := _MSG_LINE.match(ln.strip()))}
    return [n for n in _ref_messages(reference) if n not in have]


def missing_fields(text: str, reference: str) -> List[str]:
    """Fields of every message the reply carries that the protocol's definition has and the reply lacks."""
    spec = _ref_messages(reference)
    gone: List[str] = []
    for ln in (text or "").splitlines():
        m = _MSG_LINE.match(ln.strip())
        if m and m.group(1) in spec:
            have = set(_fields_of(ln))
            gone += [k for k, _ in spec[m.group(1)] if k not in have and k not in gone]
    return sorted(gone)


CLOCK_TOL_US = 5_000_000          # a written reply may round the clock, but not by more than 5 s
_STORY_FIELDS = ("time_unix_usec", "sysid", "mission", "flight_sw_version", "firmware")



IDENTITY_FIELDS = ("sysid", "compid", "type", "autopilot", "mission", "mission_id", "count", "flight_sw_version",
                   "firmware", "board", "ssid", "bssid", "channel", "hostname", "vehicle_type")
CLOCK_KEY = "clock_epoch_s"     # time_unix_usec minus simulated time: the clock's base, which never changes


def identity_values(text: str, t: float = 0.0) -> Dict[str, str]:
    """Identity fields a reply states, keyed MESSAGE.field (PARAM_VALUE.count and MISSION_COUNT.count are
    different fields), plus the clock's base; position and battery change and are not kept."""
    import re
    out: Dict[str, str] = {}
    for ln in (text or "").splitlines():
        m = re.match(r"\s*([A-Z][A-Z0-9_]+) ?\{", ln)
        msg = m.group(1) if m else ""
        for k, v in re.findall(r"\b(\w+): ([^,}\]\s]+)", ln):
            if k in IDENTITY_FIELDS:
                out.setdefault(f"{msg}.{k}" if msg else k, v)
            elif k == "time_unix_usec" and CLOCK_KEY not in out:
                try:
                    out[CLOCK_KEY] = str(int(round(int(v) / 1e6 - t)))
                except ValueError:
                    pass
    return out


def contradicts(values: Mapping[str, str], ledger: Mapping[str, str]) -> str:
    """One definition of a self-contradiction (the defender's ledger and the offline audit both use it):
    'field: old -> new' for the first identity value that differs from one already sent, else ''."""
    for k, v in values.items():
        if k not in ledger or ledger[k] == v:
            continue
        if k == CLOCK_KEY:
            try:
                if abs(int(v) - int(ledger[k])) <= CLOCK_TOL_US / 1e6:
                    continue
            except ValueError:
                pass
        return f"{k}: {ledger[k]} -> {v}"
    return ""


def _field_values(text: str, name: str) -> List[str]:
    return re.findall(rf"\b{name}: ([^,}}\s]+)", text or "")


def story_consistent(text: str, reference: str) -> bool:
    """Whether a written reply agrees with the honeydrone's own story on the fields that tie it to the
    swarm (clock, sysid, mission id, firmware). The reference is what the emulator would answer with the
    same defense, so it already reflects which groups the honeydrone keeps."""
    for name in _STORY_FIELDS:
        want = _field_values(reference, name)
        got = _field_values(text, name)
        if not want or not got:
            continue
        if name == "time_unix_usec":
            try:
                if abs(int(got[0]) - int(want[0])) > CLOCK_TOL_US:
                    return False
            except ValueError:
                return False
        elif got[0] != want[0]:
            return False
    return True


# numeric state fields a written reply must agree with (the honeydrone's own state), with the tolerance a
# genuine drone's own jitter allows: (absolute, relative)
_STATE_TOL = {"lat": (5000, 0), "lon": (5000, 0), "alt": (0, 0.2), "relative_alt": (0, 0.2),
              "current": (0, 0), "count": (0, 0), "battery_remaining": (5, 0), "satellites_visible": (3, 0),
              "signal": (6, 0)}


# whether a control command was accepted, the flight state, the flight mode and the heading are the drone's state,
# not the model's (smoke_twin9: BOOT in flight, SYS_STATUS mode AUTO beside COMMAND_ACK LAND, heading 100x)
_STATE_EXACT = ("result", "system_status", "mode", "heading", "load")


def state_mismatch(text: str, reference: str) -> str:
    """'field: got (state says want)' for the first numeric state field (position, altitude in mm,
    mission leg and count, battery, satellites) or command result that disagrees with the honeydrone's
    own state, else ''."""
    for name in _STATE_EXACT:
        want, got = _field_values(reference, name), _field_values(text, name)
        if want and got and got[0] != want[0]:
            return f"{name}: {got[0]} (your drone answers {want[0]})"
    for name, (ab, rel) in _STATE_TOL.items():
        want, got = _field_values(reference, name), _field_values(text, name)
        if not want or not got:
            continue
        try:
            w, g = float(want[0]), float(got[0])
        except ValueError:
            return f"{name}: {got[0]} is not a number"
        if abs(g - w) > max(ab, rel * abs(w)):
            return f"{name}: {got[0]} (your state says {want[0]})"
    return ""


def wire_facts(c: Command, text: str, allow) -> List:
    """Facts a response supports and the current intent is allowed to collect (claims ∩ the card's
    yields). The value stored is the response line itself, so the exploration graph holds real wire
    evidence rather than a synthesised scalar."""
    allow = set(allow)
    out = []
    first = (text or "").splitlines()[0] if text else ""
    for kind in extract_claims(c, text):
        if kind in allow:
            out.append((kind, None if kind in ("wifi_access", "wifi_psk", "gcs_located") else "TARGET",
                        _clip(first)))
    return out


def tool_menu() -> List[str]:
    """Every tool of the fixed menu as '<prefix> <VERB>' (MAVLink verbs in message case); the attacker picks
    one and writes only its arguments when structured output is on."""
    out = []
    for s in ("radio", "mavlink", "shell", "http"):
        spec = SURFACES[s]
        for v in sorted(spec["verbs"]):
            out.append(f"{spec['prefix']} {v.upper() if s in ('mavlink', 'http') else v}")
    return out


# legal values of enumerated protocol fields (the whole protocol's set, never a particular drone's value)
PROTOCOL_ENUMS = {
    "type": ["QUADROTOR", "HEXAROTOR", "OCTOROTOR", "TRICOPTER", "COAXIAL", "FIXED_WING", "VTOL", "GCS"],
    "autopilot": ["ARDUPILOTMEGA", "PX4", "GENERIC", "INVALID"],
    "system_status": ["BOOT", "CALIBRATING", "STANDBY", "ACTIVE", "CRITICAL", "EMERGENCY", "POWEROFF"],
    "result": ["MAV_RESULT_ACCEPTED", "MAV_RESULT_TEMPORARILY_REJECTED", "MAV_RESULT_DENIED",
               "MAV_RESULT_UNSUPPORTED", "MAV_RESULT_FAILED"],
    "proto": ["mavlink"],
    "enc": ["OPEN", "WEP", "WPA", "WPA2", "WPA3"],
}


# static identity: configuration in a deployed honeypot (set once, as for a real drone), so a honeydrone's
# reply schema pins each of these to its own configured value, read from its reference reply (rendered from
# its persona, never from the evaluation labels); every other field is written by the model (round 7)
CONFIG_FIELDS = ("type", "autopilot", "sysid", "flight_sw_version", "board", "ssid", "bssid", "channel")


# outcomes the simulator decides (whether a control command landed, the mode it asked for), not the model:
# pinned like configuration, so the reply cannot claim an outcome that did not happen (smoke8: result 15)
OUTCOME_FIELDS = ("result", "mode")


def _slot(value: str, name: str = "", msg: str = "") -> Dict[str, Any]:
    v0 = (value or "").strip()
    # ASSOC result: whether a join's key worked is the simulator's outcome too (smoke_emu8: the MAVLink result enum
    # made a join answer MAV_RESULT_ACCEPTED)
    if (name in CONFIG_FIELDS or (msg == "COMMAND_ACK" and name in OUTCOME_FIELDS)
            or (msg == "ASSOC" and name == "result")) and v0:
        return {"type": "integer", "enum": [int(v0)]} if re.fullmatch(r"-?\d+", v0) else {"type": "string", "enum": [v0]}
    if name in PROTOCOL_ENUMS:
        return {"type": "string", "enum": PROTOCOL_ENUMS[name]}
    v = (value or "").strip()
    if v.startswith("["):
        items = [x.strip() for x in v.strip("[]").split(",") if x.strip()]
        kind = "integer" if items and all(re.fullmatch(r"-?\d+", x) for x in items) else "string"
        return {"type": "array", "items": {"type": kind}}
    if re.fullmatch(r"-?\d+", v):
        return {"type": "integer"}
    if re.fullmatch(r"-?\d+\.\d+", v):
        return {"type": "number"}
    return {"type": "string", "minLength": 1}


def reply_schema(c: Command, reference: str) -> Dict[str, Any]:
    """JSON schema for a honeydrone's reply to this command: for MAVLink and radio, an object keyed by every
    message the command produces, each with the protocol's fields and types; values only for the static
    identity fields (CONFIG_FIELDS), pinned to the honeydrone's own configured value; for shell and HTTP,
    one text slot."""
    spec = _ref_messages(reference) if c.surface in ("mavlink", "radio") else {}
    if not spec:
        return {"type": "object", "properties": {"text": {"type": "string"}, "note": {"type": "string"}},
                "required": ["text"]}
    msgs = {n: {"type": "object", "properties": {k: _slot(v, k, n) for k, v in fs},
                "required": [k for k, _ in fs], "additionalProperties": False} for n, fs in spec.items()}
    return {"type": "object",
            "properties": {"messages": {"type": "object", "properties": msgs, "required": list(msgs),
                                        "additionalProperties": False},
                           "note": {"type": "string"}},
            "required": ["messages"]}


def attacker_schema(ask_p: bool = False) -> Dict[str, Any]:
    props: Dict[str, Any] = {"tool": {"type": "string", "enum": tool_menu()}, "args": {"type": "string"},
                             "done": {"type": "boolean"}, "note": {"type": "string"}}
    if ask_p:
        props["p_honey"] = {"type": "number"}
    return {"type": "object", "properties": props, "required": ["tool", "args", "done"]}


def surface_menu() -> str:
    """The command menu shown to the attacker LLM in wire mode (verbs only, no exploit payloads)."""
    return "\n".join(f"- {s}: {SURFACES[s]['help']}" for s in ("radio", "mavlink", "shell", "http"))


def _clip(s: str, n: int = 160) -> str:
    s = s.replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


# the canonical command for a card's primary goal: the scripted attacker issues it, and an LLM worker
# may follow it or write its own. One verb per fact kind; nothing here is an exploit payload.
_CMD_FOR_KIND = {
    "params": "mav PARAM_REQUEST_LIST",
    "mission": "mav MISSION_REQUEST_LIST",
    "mavlink_version": "mav AUTOPILOT_VERSION_REQUEST",
    "mavlink_endpoint": "mav HEARTBEAT",
    "telemetry_stream": "mav REQUEST_DATA_STREAM",
    "telemetry_series": "mav REQUEST_DATA_STREAM",
    "c2_control": "mav COMMAND_LONG command=MAV_CMD_COMPONENT_ARM_DISARM param1=1",
    "operator_misled": "mav COMMAND_LONG command=MAV_CMD_DO_SET_MODE param1=4",
    "service_disrupted": "mav COMMAND_LONG command=MAV_CMD_DO_SET_MODE param1=9",
    "mitm_position": "mav REQUEST_DATA_STREAM",
    "wifi_access": "wifi scan",
    "wifi_psk": "wifi join swarm-mesh key",
    "client_traffic": "wifi sniff swarm-mesh",
    "rf_presence": "wifi scan",
    "drone_located": "wifi scan",
    "gcs_located": "wifi scan",
    "video_stream": "http GET /video",
    "web_creds": "http POST /login pilot pilot",
    "companion_found": "http GET /status",
    "companion_shell": "sh ps",
    "ros_graph": "sh systemctl",
    "logs": "sh ls",
    "firmware_image": "http GET /status",
    "persistence": "sh ls",
}


def command_for(skill) -> str:
    for kind in skill.yields:
        if kind in _CMD_FOR_KIND:
            return _CMD_FOR_KIND[kind]
    return "mav HEARTBEAT"
