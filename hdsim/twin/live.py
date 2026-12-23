"""The live swarm twin as the episode sees it (twin: inet).

Wraps the network twin's gateway, the ground station and its telemetry mirror behind the same calls as the fake
twin (probe, reply, scan, sniff, health, close), translates the agents' names to the deployment's neutral
service names, keeps the twin's mobility fed with live positions (drones from their firmware, the simulated
attacker 150 m behind formation slot 1, spec 4a item 3), and answers for genuine drones from their firmware
(responder) and for honeydrone bodies with their live values (body_view).
"""
from __future__ import annotations

import asyncio
import math
import time
from typing import Any, Callable, Dict, List, Optional, Sequence

from hdsim.twin.compose import episode_files, stop_files
from hdsim.twin.gcs import CRUISE_ALT_M, HOME_ALT_M, HOME_LAT, HOME_LON, SwarmGcs
from hdsim.twin.mirror import Mirror
from hdsim.twin.responder import body_view, render_genuine

ATTACKER_BEHIND_M = 150.0
POSITIONS_PERIOD_S = 0.5
# A ground station declares the link lost after 3.5 s without hearing the vehicle (QGroundControl
# src/Vehicle/VehicleLinkManager.h _heartbeatMaxElpasedMSecs = 3500); shorter gaps are part of a real radio link and
# are recorded (eval.twin.mirror.gaps), not treated as a broken twin.
MIRROR_MAX_AGE_S = 3.5


def attacker_position(world: Any, t: float) -> List[float]:
    """150 m behind formation slot 1 along the formation's heading, at cruise altitude."""
    from hdsim.observe import _slot_pos
    x, y, hdg = _slot_pos(world, 1, t)
    h = math.radians(hdg)
    x -= ATTACKER_BEHIND_M * math.cos(h)
    y -= ATTACKER_BEHIND_M * math.sin(h)
    lat = HOME_LAT + y / 111_320.0
    lon = HOME_LON + x / (111_320.0 * math.cos(math.radians(HOME_LAT)))
    return [lat, lon, HOME_ALT_M + CRUISE_ALT_M]


class LiveTwin:
    mode = "inet"

    def __init__(self, world: Any, gateway: Any, link: Any, out_dir: str, slots: Dict[str, int],
                 sysid_first: Sequence[str], gcs_opaque: str, clock: Callable[[], float],
                 horizon_s: float = 900.0, clock_scale: float = 1.0) -> None:
        # clock_scale > 1 only in offline tests; the firmware streams at wall rate, so ages are wall seconds
        self.clock_scale = clock_scale
        self.w, self.gw, self.link, self.out_dir = world, gateway, link, out_dir
        self.slots, self.sysid_first, self.clock = dict(slots), list(sysid_first), clock
        self.gcs_opaque, self.horizon_s = gcs_opaque, horizon_s
        self._site_assets = {a.opaque for a in getattr(world, "assets", []) if a.role == "decoy_gcs"}
        self.mirror = Mirror()
        self.files: Dict[str, Dict[str, Any]] = {}
        self.gcs: Optional[SwarmGcs] = None
        self._tasks: List[asyncio.Task] = []
        self._closed = False
        self.problem = ""

    # ── names ──
    def service(self, name: str) -> str:
        if name == "atk":
            return "atk"
        if name == self.gcs_opaque or name in self._site_assets:
            # the hidden backup ground station has no firmware or container: it stands on the ground station's
            # site (the emulator's ground point for both) and shares that site's radio, so its traffic crosses the
            # same path and its link timing is the ground station's
            return "gcs"
        return self.files[name]["service"]

    def sysid(self, opaque: str) -> Optional[int]:
        f = self.files.get(opaque)
        return f["sysid"] if f else None

    # ── life cycle ──
    async def open(self, bring_up_s: float = 180.0) -> bool:
        self.files = episode_files(self.w, self.slots, self.out_dir, generation=time.time_ns(),
                                   sysid_first=self.sysid_first)
        sysids = [f["sysid"] for f in self.files.values()]
        self.gcs = SwarmGcs(self.link, self.mirror, self.w, sysids, self.clock,
                            slots={f["sysid"]: f["slot"] for f in self.files.values()}, horizon_s=self.horizon_s)
        if not await self.gcs.bring_up(bring_up_s):
            self.problem = self.gcs.problem
            return False
        await self._send_positions()                     # the network twin is healthy only once it has positions
        self._tasks = [asyncio.create_task(self.gcs.keep(lambda: self._closed)),
                       asyncio.create_task(self._feed_positions())]
        return True

    async def _feed_positions(self) -> None:
        while not self._closed:
            await asyncio.sleep(POSITIONS_PERIOD_S)
            await self._send_positions()

    async def _send_positions(self) -> None:
        t = self.clock()
        nodes = {"atk": attacker_position(self.w, t)}
        for opaque, f in self.files.items():
            p = self.mirror.state(f["sysid"], t).get("position") if f["sysid"] in self.mirror.series else None
            if p and p.get("lat") is not None:
                nodes[f["service"]] = [p["lat"] / 1e7, p["lon"] / 1e7, p.get("alt", 0) / 1000.0]
        try:
            await self.gw.positions(t, nodes)
        except Exception as e:                       # health() reports it; the episode then ends invalid
            self.problem = f"positions: {e}"

    async def close(self) -> None:
        if getattr(self, "_shut", False):              # closed at the episode's end, then again on the way out
            return
        self._shut = True
        self._closed = True
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        # the firmware stops with the episode (it would otherwise fly its mission and log until the next one)
        stop_files(self.out_dir, [f["service"] for f in (getattr(self, "files", None) or {}).values()])
        await self.gw.close()

    # ── the fake twin's calls ──
    async def probe(self, src: str, dst: str, nbytes: int, kind: str, t: float = 0.0) -> Dict[str, Any]:
        return await self.gw.probe(self.service(src), self.service(dst), nbytes, kind, t=t)

    async def reply(self, src: str, dst: str, nbytes: int, kind: str, t: float = 0.0,
                    frames: Optional[List[int]] = None) -> Dict[str, Any]:
        if frames:
            return await self.gw.reply(self.service(src), self.service(dst), nbytes, kind, t=t, frames=frames)
        return await self.gw.reply(self.service(src), self.service(dst), nbytes, kind, t=t)

    async def scan(self, node: str, t: float = 0.0):
        return await self.gw.scan(self.service(node), t=t)

    async def sniff(self, node: str, since_s: float, t: float = 0.0):
        return await self.gw.sniff(self.service(node), since_s, t=t)

    async def health(self) -> Dict[str, Any]:
        h = dict(await self.gw.health())
        if self.problem:
            return {**h, "ok": False, "reason": self.problem}
        sysids = [f["sysid"] for f in self.files.values()]
        fresh, stale = self.mirror.fresh(sysids, self.clock(), MIRROR_MAX_AGE_S * self.clock_scale)
        if not fresh:
            return {**h, "ok": False, "reason": f"mirror stale for sysid {', '.join(map(str, stale))}"}
        return h

    # ── replies ──
    def genuine(self, opaque: str, c: Any, t: float, fallback: Callable[[], str],
                overlay: Optional[Dict[str, Any]] = None) -> str:
        return render_genuine(c, self.sysid(opaque), self.mirror, t, airframe=self.w.swarm.airframe,
                              mission_id=self.w.swarm.mission_id, fallback=fallback, overlay=overlay)

    def body(self, opaque: str, t: float) -> Dict[str, Any]:
        sid = self.sysid(opaque)
        return body_view(self.mirror, sid, t) if sid is not None else {}

    def reference(self, opaque: str, c: Any, t: float, identity: Dict[str, Any], fallback: Callable[[], str]) -> str:
        """A honeydrone's reference reply: its story's identity over its body's live values."""
        sid = self.sysid(opaque)
        if sid is None:
            return fallback()
        return render_genuine(c, sid, self.mirror, t, airframe=self.w.swarm.airframe,
                              mission_id=str(identity.get("mission") or self.w.swarm.mission_id), fallback=fallback,
                              identity={"sysid": identity.get("sysid"), "fw": identity.get("fw")})
