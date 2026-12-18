"""In-process stand-in for the OMNeT++/INET twin, for offline tests and for checking hdsim's twin wiring.

It is a model, not the twin: hops follow the swarm's relay assignment, delay is per-hop airtime plus a MAC
backoff draw, RSSI is log-distance path loss with shadowing. Deterministic for a seed. Results from it are
never reported as twin results (eval twin.mode = "fake").
"""
from __future__ import annotations

import math
import random
from typing import Any, Dict, List, Optional, Tuple

from hdsim.observe import _slot_pos
from hdsim.world import World

RATE_BPS = 6e6          # 802.11 basic rate
RANGE_M = 300.0         # beyond this from the attacker a node is reached through the swarm


class FakeTwin:
    mode = "fake"

    def __init__(self, world: World, seed: int, slot_of=None) -> None:
        self.w = world
        self.slot_of = slot_of or (lambda n: None)   # a honeydrone flies the slot its defender gave it
        self.rng = random.Random(f"twin:{seed}")
        self.fail_health = ""

    def _pos(self, opaque: str, t: float) -> Tuple[float, float]:
        if opaque == "atk":
            x, y, _ = _slot_pos(self.w, 1, t)
            return x - 150.0, y
        n = self.w.by_opaque(opaque)
        slot = self.slot_of(n)
        slot = n.slot if slot is None else slot
        if slot is None or slot < 0 or n.role in ("gcs", "decoy_gcs"):
            return 0.0, 0.0
        x, y, _ = _slot_pos(self.w, slot, t)
        return x, y

    def _hops(self, opaque: str) -> int:
        if opaque == "atk":
            return 0
        n = self.w.by_opaque(opaque)
        return 1 + (self._hops(self.w.by_id(n.relay_via).opaque) if n.relay_via else 0)

    def _carry(self, a: str, b: str, nbytes: int, t: float) -> Dict[str, Any]:
        far = b if b != "atk" else a
        hops = self._hops(far)
        d = sum(nbytes * 8 / RATE_BPS + 0.0005 + self.rng.expovariate(1 / 0.0015) for _ in range(hops))
        return {"delay_s": round(d, 5), "hops": hops, "lost": False}

    async def probe(self, src: str, dst: str, nbytes: int, kind: str, t: float = 0.0) -> Dict[str, Any]:
        return self._carry(src, dst, nbytes, t)

    async def reply(self, src: str, dst: str, nbytes: int, kind: str, t: float = 0.0,
                    frames: Optional[List[int]] = None) -> Dict[str, Any]:
        return self._carry(src, dst, nbytes, t)

    async def scan(self, node: str, t: float = 0.0) -> List[Dict[str, Any]]:
        ax, ay = self._pos(node, t)
        out = []
        for n in self.w.nodes:
            x, y = self._pos(n.opaque, t)
            dist = max(1.0, math.hypot(x - ax, y - ay))
            rssi = -40.0 - 25.0 * math.log10(dist) + self.rng.gauss(0, 2.0)
            out.append({"node": n.opaque, "rssi_dbm": round(max(-99.0, min(-21.0, rssi)), 1)})
        return out

    async def sniff(self, node: str, since_s: float, t: float = 0.0) -> List[Dict[str, Any]]:
        return []

    async def health(self) -> Dict[str, Any]:
        return {"ok": not self.fail_health, "reason": self.fail_health}

    async def close(self) -> None:
        pass
