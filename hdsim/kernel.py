"""Discrete-event kernel: simulated seconds, deterministic FIFO tie-break, cancellation.

Real-time mode (twin cells, spec section 5): an event fires when the wall clock reaches its time (times
`scale`), each handler runs as its own task so a slow model call does not hold back other events, and inside a
handler `now` is that handler's event time, exactly as in discrete-event mode; the model's measured time that
the episode adds to its next schedule has then really elapsed. `lags` records wall - event time at each firing.
"""
from __future__ import annotations

import asyncio
import contextvars
import heapq
import random
import time
from dataclasses import dataclass, field
from typing import Dict, Awaitable, Callable, List, Optional, Set, Tuple


@dataclass(order=True)
class Event:
    time: float
    seq: int
    kind: str = field(compare=False)
    payload: dict = field(compare=False, default_factory=dict)


class Kernel:
    def __init__(self, seed: int, realtime: bool = False, scale: float = 1.0):
        self._now: float = 0.0
        self.rng = random.Random(seed)
        self._q: List[Event] = []
        self._seq = 0
        self._dead: Set[int] = set()
        self.realtime, self.scale = bool(realtime), float(scale)
        self.lags: List[float] = []
        self.late_at_schedule: List[float] = []   # per fired event: how far in the past it already was when scheduled
        self._late: Dict[int, float] = {}
        # (event time, kind, kind of the handler that scheduled it, how late) for each late event
        self.late_events: List[Tuple[float, str, str, float]] = []
        self._ctx_now: contextvars.ContextVar = contextvars.ContextVar(f"now{id(self)}", default=None)
        self._ctx_kind: contextvars.ContextVar = contextvars.ContextVar(f"kind{id(self)}", default="")
        self._t0: Optional[float] = None

    @property
    def now(self) -> float:
        v = self._ctx_now.get()
        return self._now if v is None else v

    @now.setter
    def now(self, v: float) -> None:
        self._now = float(v)

    def wall(self) -> float:
        """Simulated seconds of wall clock since the real-time run started."""
        return 0.0 if self._t0 is None else (time.monotonic() - self._t0) * self.scale

    def schedule(self, delay: float, kind: str, **payload) -> Event:
        t = self.now + max(0.0, float(delay))
        late = 0.0
        if self.realtime and self._t0 is not None and t < self.wall():
            # real time has already passed this point (work the handler did not add to its delay): the event
            # happens now, and how late the schedule was is recorded
            late, t = self.wall() - t, self.wall()
        ev = Event(t, self._seq, kind, payload)
        if late > 0:
            self._late[ev.seq] = late
            self.late_events.append((round(t, 3), kind, self._ctx_kind.get(), round(late, 3)))
        self._seq += 1
        heapq.heappush(self._q, ev)
        return ev

    def cancel(self, ev: Event) -> None:
        self._dead.add(ev.seq)

    def pending(self) -> List[Event]:
        return [e for e in self._q if e.seq not in self._dead]

    def pop(self) -> Optional[Event]:
        while self._q:
            ev = heapq.heappop(self._q)
            if ev.seq in self._dead:
                continue
            self.now = ev.time
            return ev
        return None

    async def run_until(self, t_end: float, handler: Callable[[Event], Awaitable[None]],
                        stop: Callable[[], bool] = lambda: False) -> None:
        if self.realtime:
            return await self._run_realtime(t_end, handler, stop)
        while True:
            while self._q and self._q[0].seq in self._dead:
                heapq.heappop(self._q)
            nxt = self._q[0] if self._q else None
            if nxt is None or nxt.time > t_end or stop():
                break
            await handler(self.pop())
        self.now = max(self.now, t_end) if not stop() else self.now

    async def _run_realtime(self, t_end: float, handler: Callable[[Event], Awaitable[None]],
                            stop: Callable[[], bool]) -> None:
        if self._t0 is None:
            self._t0 = time.monotonic() - self._now / self.scale
        tasks: Set[asyncio.Task] = set()
        tick = 0.02                                       # wall seconds between looks at the queue

        errors: List[BaseException] = []

        async def run(ev: Event) -> None:
            self._ctx_now.set(ev.time)
            self._ctx_kind.set(ev.kind)
            try:
                await handler(ev)
            except asyncio.CancelledError:
                raise
            except BaseException as e:          # a handler's failure ends the run, as in discrete mode
                errors.append(e)

        try:
            while not stop():
                if errors:
                    raise errors[0]
                while self._q and self._q[0].seq in self._dead:
                    heapq.heappop(self._q)
                nxt = self._q[0] if self._q else None
                if nxt is not None and nxt.time <= t_end and nxt.time <= self.wall():
                    ev = heapq.heappop(self._q)
                    self.lags.append(self.wall() - ev.time)
                    self.late_at_schedule.append(self._late.pop(ev.seq, 0.0))
                    self._now = max(self._now, ev.time)
                    t = asyncio.create_task(run(ev))
                    tasks.add(t)
                    t.add_done_callback(tasks.discard)
                    continue
                if not tasks and (nxt is None or nxt.time > t_end):
                    break
                wait = tick if nxt is None else min(tick, max(0.0, (nxt.time - self.wall()) / self.scale))
                await asyncio.sleep(wait)
                if errors:
                    raise errors[0]
        finally:
            for t in list(tasks):
                if not t.done():
                    t.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
        self._now = max(self._now, t_end) if not stop() else self._now


def late_summary(late_events: List[Tuple[float, str, str, float]], top: int = 10) -> Dict[str, object]:
    """Late events grouped by the handler whose unmeasured work made them late, plus the `top` worst."""
    by: Dict[str, Dict[str, float]] = {}
    for _, _, h, late in late_events:
        d = by.setdefault(h or "(top level)", {"n": 0, "max_s": 0.0, "sum_s": 0.0})
        d["n"] += 1
        d["max_s"] = max(d["max_s"], late)
        d["sum_s"] = round(d["sum_s"] + late, 3)
    worst = sorted(late_events, key=lambda e: -e[3])[:top]
    return {"by_handler": by, "worst": [{"t": t, "kind": k, "by": h, "late_s": x} for t, k, h, x in worst]}
