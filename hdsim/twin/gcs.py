"""The swarm's own ground station for the twin: brings every SITL drone up and flies hdsim's formation.

This is the operator's legitimate traffic (fetch parameters, firmware identity and mission, GUIDED mode, arm,
take off, position targets). Everything it receives goes into the Mirror. It never relays anything an
attacker wrote.
"""
from __future__ import annotations

import asyncio
import math
from typing import Any, Callable, Dict, List, Optional, Sequence

from hdsim.observe import _slot_pos
from hdsim.twin.mirror import Mirror

HOME_LAT, HOME_LON = 37.241861, -115.796917  # Damn Vulnerable Drone's SITL home (simulator stages.py --custom-location)
HOME_ALT_M = 137.0
CRUISE_ALT_M = 50.0
GUIDED = 4                                    # ArduCopter custom mode
MSG_AUTOPILOT_VERSION = 148


def formation_target(world: Any, slot: int, t: float) -> Dict[str, Any]:
    x, y, hdg = _slot_pos(world, slot, t)
    lat = HOME_LAT + y / 111_320.0
    lon = HOME_LON + x / (111_320.0 * math.cos(math.radians(HOME_LAT)))
    return {"lat_int": int(round(lat * 1e7)), "lon_int": int(round(lon * 1e7)), "alt": CRUISE_ALT_M,
            "yaw": math.radians(hdg)}


class SwarmGcs:
    """link: send(sysid, mtype, **fields) and async recv(timeout) -> (sysid, mtype, fields) | None."""

    def __init__(self, link: Any, mirror: Mirror, world: Any, sysids: Sequence[int],
                 clock: Callable[[], float], slots: Optional[Dict[int, int]] = None) -> None:
        self.link, self.mirror, self.w, self.sysids, self.clock = link, mirror, world, list(sysids), clock
        air = [n for n in world.nodes if n.slot is not None and n.slot >= 0 and n.role not in ("gcs", "decoy_gcs")]
        self.slots = slots or {sid: air[i].slot for i, sid in enumerate(self.sysids) if i < len(air)}
        self.problem = ""

    async def pump(self, timeout: float = 0.05) -> int:
        """Move everything waiting on the link into the mirror; returns how many messages."""
        n = 0
        while True:
            m = await self.link.recv(timeout)
            if m is None:
                return n
            sid, mtype, fields = m
            self.mirror.ingest(int(sid), mtype, fields, self.clock())
            n += 1

    async def bring_up(self, timeout_s: float = 60.0) -> bool:
        loop = asyncio.get_event_loop()
        end = loop.time() + timeout_s
        while loop.time() < end and not all(s in self.mirror.last for s in self.sysids):
            await self.pump(0.05)
        missing = [s for s in self.sysids if s not in self.mirror.last]
        if missing:
            self.problem = f"no heartbeat from sysid {', '.join(map(str, missing))}"
            return False
        for sid in self.sysids:
            now = self.clock()
            self.link.send(sid, "PARAM_REQUEST_LIST")
            self.mirror.request(sid, "PARAM_VALUE", now)
            self.link.send(sid, "COMMAND_LONG", command="MAV_CMD_REQUEST_MESSAGE", param1=MSG_AUTOPILOT_VERSION)
            self.mirror.request(sid, "AUTOPILOT_VERSION", now)
            self.link.send(sid, "MISSION_REQUEST_LIST")
            self.mirror.request(sid, "MISSION_COUNT", now)
            self.link.send(sid, "SET_MODE", custom_mode=GUIDED)
            self.link.send(sid, "COMMAND_LONG", command="MAV_CMD_COMPONENT_ARM_DISARM", param1=1)
            self.link.send(sid, "COMMAND_LONG", command="MAV_CMD_NAV_TAKEOFF", param7=CRUISE_ALT_M)
        await self.pump(0.05)
        return True

    def steer(self, t: float) -> None:
        """One round of position targets: each drone to its formation slot at time t."""
        for sid in self.sysids:
            if sid in self.slots:
                self.link.send(sid, "SET_POSITION_TARGET_GLOBAL_INT", **formation_target(self.w, self.slots[sid], t))

    async def fly(self, until: Callable[[], bool], period_s: float = 0.5) -> None:
        while not until():
            self.steer(self.clock())
            await self.pump(period_s)


class PymavlinkLink:
    """A real MAVLink link for the PC (pymavlink, imported lazily so CI never needs it)."""

    def __init__(self, url: str, source_system: int = 255) -> None:
        from pymavlink import mavutil
        self.mavutil = mavutil
        self.m = mavutil.mavlink_connection(url, source_system=source_system)

    def send(self, sysid: int, mtype: str, **f: Any) -> None:
        mv, ml = self.m.mav, self.mavutil.mavlink
        if mtype == "PARAM_REQUEST_LIST":
            mv.param_request_list_send(sysid, 1)
        elif mtype == "MISSION_REQUEST_LIST":
            mv.mission_request_list_send(sysid, 1)
        elif mtype == "SET_MODE":
            mv.set_mode_send(sysid, ml.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED, int(f["custom_mode"]))
        elif mtype == "COMMAND_LONG":
            ps = [float(f.get(f"param{i}", 0.0)) for i in range(1, 8)]
            mv.command_long_send(sysid, 1, getattr(ml, f["command"]), 0, *ps)
        elif mtype == "SET_POSITION_TARGET_GLOBAL_INT":
            mask = 0b0000_1111_1111_1000           # position only
            mv.set_position_target_global_int_send(0, sysid, 1, ml.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT, mask,
                                                   f["lat_int"], f["lon_int"], f["alt"], 0, 0, 0, 0, 0, 0,
                                                   f.get("yaw", 0.0), 0)
        else:
            raise ValueError(mtype)

    async def recv(self, timeout: float):
        msg = await asyncio.get_event_loop().run_in_executor(None, lambda: self.m.recv_match(blocking=True, timeout=timeout))
        if msg is None or msg.get_type() == "BAD_DATA":
            return None
        return msg.get_srcSystem(), msg.get_type(), msg.to_dict()
