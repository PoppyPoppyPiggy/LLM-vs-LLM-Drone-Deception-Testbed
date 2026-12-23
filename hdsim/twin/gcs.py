"""The swarm's own ground station for the twin: brings every SITL drone up and flies hdsim's formation.

This is the operator's legitimate traffic (fetch parameters, firmware identity and mission, GUIDED mode, arm,
take off, position targets). Everything it receives goes into the Mirror. It never relays anything an
attacker wrote.
"""
from __future__ import annotations

import asyncio
import collections
import math
from typing import Any, Callable, Dict, List, Optional, Sequence

from hdsim.observe import _slot_pos
from hdsim.twin.mirror import Mirror

HOME_LAT, HOME_LON = 37.241861, -115.796917  # Damn Vulnerable Drone's SITL home (simulator stages.py --custom-location)
HOME_ALT_M = 137.0
CRUISE_ALT_M = 50.0
GUIDED, AUTO = 4, 3                           # ArduCopter custom modes
MSG_AUTOPILOT_VERSION = 148
# Telemetry rates the ground station requests from each drone, as Mission Planner does by default
# (ArduPilot/MissionPlanner ExtLibs/ArduPilot/CurrentState.cs: attitude 4 Hz -> EXTRA1/EXTRA2, position 2,
# status 2 -> EXTENDED_STATUS, sensors 2 -> EXTRA3/RAW_SENSORS, rc 2). The firmware's own defaults are 0.
STREAM_RATES_HZ = {"EXTENDED_STATUS": 2, "POSITION": 2, "EXTRA1": 4, "EXTRA2": 4, "EXTRA3": 2,
                   "RAW_SENSORS": 2, "RC_CHANNELS": 2}


def formation_target(world: Any, slot: int, t: float) -> Dict[str, Any]:
    x, y, hdg = _slot_pos(world, slot, t)
    lat = HOME_LAT + y / 111_320.0
    lon = HOME_LON + x / (111_320.0 * math.cos(math.radians(HOME_LAT)))
    return {"lat_int": int(round(lat * 1e7)), "lon_int": int(round(lon * 1e7)), "alt": CRUISE_ALT_M,
            "yaw": math.radians(hdg)}


class SwarmGcs:
    """The swarm operator's ground station (legitimate traffic only). Brings every drone up the way a fielded
    swarm is flown: parameter table, firmware version, each drone's own mission (its formation slot's route at
    the swarm speed), arm in GUIDED once the firmware's pre-arm checks pass, take off, then AUTO.

    link: send(sysid, mtype, **fields) and async recv(timeout) -> (sysid, mtype, fields) | None."""
    ARM_RETRY_S = 2.0
    SHARED_SLOT_DZ_M = 5.0                       # spec 4a item 1: a second body on one slot flies 5 m higher

    def __init__(self, link: Any, mirror: Mirror, world: Any, sysids: Sequence[int],
                 clock: Callable[[], float], slots: Optional[Dict[int, int]] = None,
                 horizon_s: float = 900.0) -> None:
        self.link, self.mirror, self.w, self.sysids, self.clock = link, mirror, world, list(sysids), clock
        air = [n for n in world.nodes if n.slot is not None and n.slot >= 0 and n.role not in ("gcs", "decoy_gcs")]
        self.slots = slots or {sid: air[i].slot for i, sid in enumerate(self.sysids) if i < len(air)}
        self.horizon_s = float(horizon_s)
        self.problem = ""
        self.mission_ok: set = set()
        self._missions: Dict[int, List[Dict[str, Any]]] = {}
        self._upload_started: set = set()

    PUMP_BUDGET_S = 0.1
    # a ground station announces itself with HEARTBEAT (MAV_TYPE_GCS) at 1 Hz (MAVLink heartbeat microservice,
    # mavlink.io/en/services/heartbeat.html; QGroundControl and Mission Planner send it at 1 Hz)
    HEARTBEAT_S = 1.0

    def heartbeat_due(self) -> None:
        """Send the GCS heartbeat (broadcast, no target) when one is due on the episode clock."""
        now = self.clock()
        last = self.__dict__.get("_hb_t")
        if last is None or now - last >= self.HEARTBEAT_S - 1e-9:
            self.link.send(0, "HEARTBEAT")
            self._hb_t = now if last is None else last + self.HEARTBEAT_S * ((now - last) // self.HEARTBEAT_S)
    RETRY_S = 2.0          # an unanswered request is sent again, as ground stations do (the firmware may be booting)

    # ── link ──
    async def pump(self, timeout: float = 0.05) -> int:
        """Move what is waiting on the link into the mirror and serve mission uploads; returns how many. Returns
        after a `timeout` gap or after PUMP_BUDGET_S, whichever first: a swarm streaming at the requested rates
        never leaves a gap, and the caller's deadlines and uploads must still run."""
        n = 0
        loop = asyncio.get_event_loop()
        stop = loop.time() + max(timeout, self.PUMP_BUDGET_S)
        self.heartbeat_due()
        while loop.time() < stop:
            m = await self.link.recv(timeout)
            if m is None:
                return n
            sid, mtype, fields = m
            sid = int(sid)
            self.mirror.ingest(sid, mtype, fields, self.clock())
            if mtype in ("MISSION_REQUEST_INT", "MISSION_REQUEST") and sid in self._missions:
                self._upload_started.add(sid)
                items = self._missions[sid]
                seq = int(fields.get("seq", 0))
                if 0 <= seq < len(items):
                    self.link.send(sid, "MISSION_ITEM_INT", **items[seq])
            elif mtype == "MISSION_ACK" and sid in self._missions and int(fields.get("type", 1)) == 0:
                self.mission_ok.add(sid)
            n += 1
        return n

    def _armed(self, sid: int) -> bool:
        hb = self.mirror.state(sid, self.clock()).get("heartbeat", {}) if sid in self.mirror.series else {}
        return bool(int(hb.get("base_mode", 0)) & 128)

    # ── mission ──
    def _dz(self, sid: int) -> float:
        same = [s for s in self.sysids if self.slots.get(s) == self.slots.get(sid)]
        return self.SHARED_SLOT_DZ_M * same.index(sid) if sid in same else 0.0

    def mission(self, sid: int) -> List[Dict[str, Any]]:
        """Seq 0 home, 1 take-off, then the slot's route corners over the horizon (ArduPilot mission layout)."""
        slot, alt = self.slots[sid], CRUISE_ALT_M + self._dz(sid)
        p = self.w.swarm
        n_corners = min(28, int(math.ceil(self.horizon_s / p.leg_period_s)) + 1)
        pts = [formation_target(self.w, slot, k * p.leg_period_s) for k in range(n_corners + 1)]
        items = [{"command": "MAV_CMD_NAV_WAYPOINT", "x": pts[0]["lat_int"], "y": pts[0]["lon_int"], "z": 0.0},
                 {"command": "MAV_CMD_NAV_TAKEOFF", "x": pts[0]["lat_int"], "y": pts[0]["lon_int"], "z": alt}]
        items += [{"command": "MAV_CMD_NAV_WAYPOINT", "x": q["lat_int"], "y": q["lon_int"], "z": alt} for q in pts[1:]]
        return [dict(it, seq=i, count=len(items)) for i, it in enumerate(items)]

    STREAM_MIN_POS = 3          # positions within STREAM_WINDOW_S that show a configured stream (2 Hz requested)
    STREAM_WINDOW_S = 2.0

    def _streaming(self, sid: int) -> bool:
        ts = self.mirror.series.get(sid, {}).get("GLOBAL_POSITION_INT", ([], []))[0]
        now = self.clock()
        return sum(1 for x in ts if now - self.STREAM_WINDOW_S <= x <= now + 1e-9) >= self.STREAM_MIN_POS

    def _answered(self, sid: int) -> bool:
        """Parameters received and positions arriving at the requested rate (a firmware that is still booting can
        send one message of each stream and fall silent)."""
        return bool(self.mirror.params.get(sid)) and self._streaming(sid)

    def _request_streams(self, sid: int) -> None:
        for stream, hz in STREAM_RATES_HZ.items():
            self.link.send(sid, "REQUEST_DATA_STREAM", stream=stream, rate_hz=hz)

    async def _setup(self, deadline: float) -> bool:
        """Stream rates, parameter download, version and speed; repeated every RETRY_S to a drone that has not yet
        answered with parameters and position (the first requests can reach a firmware that is still booting)."""
        loop = asyncio.get_event_loop()
        first = True
        while loop.time() < deadline:
            todo = [s for s in self.sysids if not self._answered(s)]
            if not todo:
                return True
            for sid in todo:
                self._request_streams(sid)
                now = self.clock()
                if not self.mirror.params.get(sid):
                    self.link.send(sid, "PARAM_REQUEST_LIST")
                    self.mirror.request(sid, "PARAM_VALUE", now, resend=not first)
                self.link.send(sid, "COMMAND_LONG", command="MAV_CMD_REQUEST_MESSAGE", param1=MSG_AUTOPILOT_VERSION)
                self.mirror.request(sid, "AUTOPILOT_VERSION", now, resend=not first)
                self.link.send(sid, "PARAM_SET", param_id="WPNAV_SPEED",
                               param_value=round(self.w.swarm.speed * 100.0))
            first = False
            t_end = loop.time() + self.RETRY_S
            await self.pump(0.05)
            while loop.time() < t_end and not all(self._answered(s) for s in self.sysids):
                await self.pump(0.05)
        self.problem = f"no parameters/position from sysid {', '.join(str(s) for s in self.sysids if not self._answered(s))}"
        return False

    async def _upload(self, deadline: float) -> bool:
        loop = asyncio.get_event_loop()
        for sid in self.sysids:
            self._missions[sid] = self.mission(sid)
        while loop.time() < deadline and not all(s in self.mission_ok for s in self.sysids):
            for sid in self.sysids:              # (re)start the upload where the drone has not asked for item 0
                if sid not in self._upload_started and sid not in self.mission_ok:
                    self.link.send(sid, "MISSION_COUNT", count=len(self._missions[sid]))
            t_end = loop.time() + self.RETRY_S
            await self.pump(0.05)
            while loop.time() < t_end and not all(s in self.mission_ok for s in self.sysids):
                await self.pump(0.05)
        missing = [s for s in self.sysids if s not in self.mission_ok]
        if missing:
            self.problem = f"mission upload not acknowledged by sysid {', '.join(map(str, missing))}"
        return not missing

    async def _arm(self, deadline: float) -> bool:
        loop = asyncio.get_event_loop()
        while loop.time() < deadline:
            todo = [s for s in self.sysids if not self._armed(s)]
            if not todo:
                return True
            for sid in todo:                     # pre-arm checks (EKF, GPS) pass some seconds after boot
                self.link.send(sid, "SET_MODE", custom_mode=GUIDED)
                self.link.send(sid, "COMMAND_LONG", command="MAV_CMD_COMPONENT_ARM_DISARM", param1=1)
            t_end = loop.time() + self.ARM_RETRY_S
            await self.pump(0.05)
            while loop.time() < t_end:
                await self.pump(0.05)
        self.problem = f"not armed: sysid {', '.join(str(s) for s in self.sysids if not self._armed(s))}"
        return False

    async def bring_up(self, timeout_s: float = 120.0) -> bool:
        loop = asyncio.get_event_loop()
        end = loop.time() + timeout_s
        while loop.time() < end and not all(s in self.mirror.last for s in self.sysids):
            await self.pump(0.05)
        missing = [s for s in self.sysids if s not in self.mirror.last]
        if missing:
            self.problem = f"no heartbeat from sysid {', '.join(map(str, missing))}"
            return False
        if not await self._setup(end) or not await self._upload(end) or not await self._arm(end):
            return False
        for sid in self.sysids:
            self.link.send(sid, "COMMAND_LONG", command="MAV_CMD_NAV_TAKEOFF", param7=CRUISE_ALT_M + self._dz(sid))
        while loop.time() < end:
            alts = [self.mirror.state(s, self.clock()).get("position", {}).get("relative_alt", 0) / 1000.0
                    for s in self.sysids]
            if all(a >= 0.9 * CRUISE_ALT_M for a in alts):
                break
            await self.pump(0.1)
        else:
            self.problem = "take-off did not reach cruise altitude"
            return False
        for sid in self.sysids:
            self.link.send(sid, "SET_MODE", custom_mode=AUTO)
            self.link.send(sid, "MISSION_REQUEST_LIST")
            self.mirror.request(sid, "MISSION_COUNT", self.clock())
        await self.pump(0.05)
        return True

    async def keep(self, until: Callable[[], bool], period_s: float = 0.5) -> None:
        """During the episode: keep the mirror current (the drones fly their missions in AUTO). A drone still heard
        whose stream has stopped is asked for its streams again, every RETRY_S at most, as ground stations do."""
        asked: Dict[int, float] = {}
        loop = asyncio.get_event_loop()
        while not until():
            await self.pump(period_s)
            for sid in self.sysids:
                if sid in self.mirror.last and not self._streaming(sid) \
                        and loop.time() - asked.get(sid, -1e9) >= self.RETRY_S:
                    self._request_streams(sid)
                    self.mirror.stream_rerequest(sid, self.clock())
                    asked[sid] = loop.time()


class PymavlinkLink:
    """A real MAVLink link for the PC (pymavlink, imported lazily so CI never needs it)."""

    def __init__(self, url: str, source_system: int = 255) -> None:
        from pymavlink import mavutil
        self.mavutil = mavutil
        self.m = mavutil.mavlink_connection(url, source_system=source_system)

    def send(self, sysid: int, mtype: str, **f: Any) -> None:
        mv, ml = self.m.mav, self.mavutil.mavlink
        if mtype == "HEARTBEAT":
            mv.heartbeat_send(ml.MAV_TYPE_GCS, ml.MAV_AUTOPILOT_INVALID, 0, 0, ml.MAV_STATE_ACTIVE)
        elif mtype == "PARAM_REQUEST_LIST":
            mv.param_request_list_send(sysid, 1)
        elif mtype == "REQUEST_DATA_STREAM":
            mv.request_data_stream_send(sysid, 1, getattr(ml, "MAV_DATA_STREAM_" + f["stream"]), int(f["rate_hz"]), 1)
        elif mtype == "MISSION_REQUEST_LIST":
            mv.mission_request_list_send(sysid, 1)
        elif mtype == "SET_MODE":
            mv.set_mode_send(sysid, ml.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED, int(f["custom_mode"]))
        elif mtype == "COMMAND_LONG":
            ps = [float(f.get(f"param{i}", 0.0)) for i in range(1, 8)]
            mv.command_long_send(sysid, 1, getattr(ml, f["command"]), 0, *ps)
        elif mtype == "PARAM_SET":
            mv.param_set_send(sysid, 1, f["param_id"].encode(), float(f["param_value"]),
                              ml.MAV_PARAM_TYPE_REAL32)
        elif mtype == "MISSION_COUNT":
            mv.mission_count_send(sysid, 1, int(f["count"]), ml.MAV_MISSION_TYPE_MISSION)
        elif mtype == "MISSION_ITEM_INT":
            frame = ml.MAV_FRAME_GLOBAL if f["seq"] == 0 else ml.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT
            mv.mission_item_int_send(sysid, 1, int(f["seq"]), frame, getattr(ml, f["command"]),
                                     0, 1, 0, 0, 0, 0, int(f["x"]), int(f["y"]), float(f["z"]),
                                     ml.MAV_MISSION_TYPE_MISSION)
        elif mtype == "SET_POSITION_TARGET_GLOBAL_INT":
            mask = 0b0000_1111_1111_1000           # position only
            mv.set_position_target_global_int_send(0, sysid, 1, ml.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT, mask,
                                                   f["lat_int"], f["lon_int"], f["alt"], 0, 0, 0, 0, 0, 0,
                                                   f.get("yaw", 0.0), 0)
        else:
            raise ValueError(mtype)

    BATCH = 256

    def _read_batch(self, timeout: float) -> list:
        """Reader thread: wait up to `timeout` for one message, then take whatever else is already waiting."""
        out = []
        m = self.m.recv_match(blocking=True, timeout=timeout)
        while m is not None and len(out) < self.BATCH:
            if m.get_type() != "BAD_DATA":
                out.append((m.get_srcSystem(), m.get_type(), m.to_dict()))
            m = self.m.recv_match(blocking=False)
        if m is not None and m.get_type() != "BAD_DATA":
            out.append((m.get_srcSystem(), m.get_type(), m.to_dict()))
        return out

    async def recv(self, timeout: float):
        """One message, or None after `timeout` with nothing; messages come from the reader thread in batches so
        the episode's loop makes one round trip per batch, not per message."""
        buf = self.__dict__.setdefault("_buf", collections.deque())
        if not buf:
            buf.extend(await asyncio.get_event_loop().run_in_executor(None, self._read_batch, timeout))
        return buf.popleft() if buf else None
