"""Client for the OMNeT++/INET twin's gateway app: async JSON lines over one TCP stream."""
from __future__ import annotations

import asyncio
import itertools
from typing import Any, Dict, List, Optional

from hdsim.twin import protocol


class TwinInvalid(RuntimeError):
    """The twin answered out of protocol, too late, or reported itself unhealthy: the episode is invalid."""


class InetGateway:
    TIMEOUT_S = 10.0

    def __init__(self, reader: Any, writer: Any) -> None:
        self.r, self.w = reader, writer
        self.ids = itertools.count(1)
        self.lock = asyncio.Lock()

    @classmethod
    def from_streams(cls, reader: Any, writer: Any) -> "InetGateway":
        return cls(reader, writer)

    @classmethod
    async def connect(cls, addr: str) -> "InetGateway":
        host, _, port = addr.rpartition(":")
        r, w = await asyncio.open_connection(host or "127.0.0.1", int(port))
        return cls(r, w)

    async def _ask(self, req: Dict[str, Any], want: str) -> Dict[str, Any]:
        async with self.lock:          # one request in flight: answers come back in order
            i = next(self.ids)
            self.w.write(protocol.encode({**req, "id": i}).encode())
            await self.w.drain()
            try:
                line = await asyncio.wait_for(self.r.readline(), self.TIMEOUT_S)
                m = protocol.decode(line.decode() if isinstance(line, bytes) else line)
            except (asyncio.TimeoutError, ValueError) as e:
                raise TwinInvalid(f"{req['op']}: {e or 'timeout'}") from e
            if m["op"] != want or m["id"] != i:
                raise TwinInvalid(f"{req['op']}: answer {m['op']} #{m['id']} for #{i}")
            return m

    async def probe(self, src: str, dst: str, nbytes: int, kind: str, t: float = 0.0) -> Dict[str, Any]:
        return await self._ask({"op": "probe", "src": src, "dst": dst, "bytes": int(nbytes), "kind": kind, "t": t}, "delivered")

    async def reply(self, src: str, dst: str, nbytes: int, kind: str, t: float = 0.0,
                    frames: Optional[List[int]] = None) -> Dict[str, Any]:
        req = {"op": "reply", "src": src, "dst": dst, "bytes": int(nbytes), "kind": kind, "t": t}
        if frames:
            req["frames"] = [int(x) for x in frames]
        return await self._ask(req, "arrived")

    async def scan(self, node: str, t: float = 0.0) -> List[Dict[str, Any]]:
        return (await self._ask({"op": "scan", "node": node, "t": t}, "bss"))["bss"]

    async def sniff(self, node: str, since_s: float, t: float = 0.0) -> List[Dict[str, Any]]:
        return (await self._ask({"op": "sniff", "node": node, "since_s": since_s, "t": t}, "frames"))["frames"]

    async def positions(self, t: float, nodes: Dict[str, List[float]]) -> None:
        await self._ask({"op": "positions", "t": t, "nodes": {k: [float(x) for x in v] for k, v in nodes.items()}}, "ok")

    async def health(self) -> Dict[str, Any]:
        return await self._ask({"op": "health"}, "health")

    async def close(self) -> None:
        close = getattr(self.w, "close", None)
        if close:
            close()
