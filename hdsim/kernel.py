"""Discrete-event kernel: simulated seconds, deterministic FIFO tie-break, cancellation."""
from __future__ import annotations

import heapq
import random
from dataclasses import dataclass, field
from typing import Awaitable, Callable, List, Optional, Set


@dataclass(order=True)
class Event:
    time: float
    seq: int
    kind: str = field(compare=False)
    payload: dict = field(compare=False, default_factory=dict)


class Kernel:
    def __init__(self, seed: int):
        self.now: float = 0.0
        self.rng = random.Random(seed)
        self._q: List[Event] = []
        self._seq = 0
        self._dead: Set[int] = set()

    def schedule(self, delay: float, kind: str, **payload) -> Event:
        ev = Event(self.now + max(0.0, float(delay)), self._seq, kind, payload)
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
        while True:
            while self._q and self._q[0].seq in self._dead:
                heapq.heappop(self._q)
            nxt = self._q[0] if self._q else None
            if nxt is None or nxt.time > t_end or stop():
                break
            await handler(self.pop())
        self.now = max(self.now, t_end) if not stop() else self.now
