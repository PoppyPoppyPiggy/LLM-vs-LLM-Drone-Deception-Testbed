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
        self.write_lock = asyncio.Lock()
        self.pending: Dict[int, Any] = {}      # request id -> future of its answer
        self.reader: Optional[asyncio.Task] = None
        self.failed: Optional[TwinInvalid] = None

    @classmethod
    def from_streams(cls, reader: Any, writer: Any) -> "InetGateway":
        return cls(reader, writer)

    @classmethod
    async def connect(cls, addr: str) -> "InetGateway":
        host, _, port = addr.rpartition(":")
        r, w = await asyncio.open_connection(host or "127.0.0.1", int(port))
        return cls(r, w)

    async def _read(self) -> None:
        """The twin answers each request by its id, a lost frame only after its timeout (Modules.ned lostTimeout), so
        several requests are in flight at once: a position update never waits behind a frame the twin is waiting on."""
        try:
            while True:
                line = await self.r.readline()
                if not line:
                    raise TwinInvalid("the twin closed the connection")
                try:
                    m = protocol.decode(line.decode() if isinstance(line, bytes) else line)
                except ValueError as e:
                    raise TwinInvalid(f"bad answer: {e}") from e
                f = self.pending.pop(m.get("id"), None)
                if f is None:
                    raise TwinInvalid(f"answer {m.get('op')} #{m.get('id')} for no request")
                if not f.done():
                    f.set_result(m)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.failed = e if isinstance(e, TwinInvalid) else TwinInvalid(str(e))
            for f in self.pending.values():
                if not f.done():
                    f.set_exception(self.failed)
            self.pending.clear()

    async def _ask(self, req: Dict[str, Any], want: str) -> Dict[str, Any]:
        if self.failed:
            raise self.failed
        if self.reader is None:
            self.reader = asyncio.ensure_future(self._read())
        i = next(self.ids)
        f = asyncio.get_running_loop().create_future()
        self.pending[i] = f
        async with self.write_lock:    # whole lines only
            self.w.write(protocol.encode({**req, "id": i}).encode())
            await self.w.drain()
        try:
            m = await asyncio.wait_for(asyncio.shield(f), self.TIMEOUT_S)
        except asyncio.TimeoutError as e:
            self.pending.pop(i, None)
            raise TwinInvalid(f"{req['op']}: timeout") from e
        if m["op"] != want:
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
        if self.reader is not None:
            self.reader.cancel()
            await asyncio.gather(self.reader, return_exceptions=True)
        close = getattr(self.w, "close", None)
        if close:
            close()
