import asyncio
import unittest

from hdsim.kernel import Kernel


class KernelTest(unittest.TestCase):
    def test_same_time_fifo(self):
        k = Kernel(1)
        k.schedule(5, "a"); k.schedule(5, "b"); k.schedule(1, "c")
        self.assertEqual([k.pop().kind for _ in range(3)], ["c", "a", "b"])

    def test_cancel_skips(self):
        k = Kernel(1)
        e = k.schedule(1, "x"); k.schedule(2, "y")
        k.cancel(e)
        self.assertEqual(k.pop().kind, "y")
        self.assertIsNone(k.pop())

    def test_run_until_stops_at_window(self):
        k = Kernel(1); seen = []
        k.schedule(100, "early"); k.schedule(1300, "late")

        async def h(ev):
            seen.append(ev.kind)
        asyncio.run(k.run_until(1200, h))
        self.assertEqual(seen, ["early"])
        self.assertEqual(k.now, 1200)

    def test_handler_can_schedule(self):
        k = Kernel(1); seen = []
        k.schedule(10, "a")

        async def h(ev):
            seen.append((ev.kind, ev.time))
            if ev.kind == "a":
                k.schedule(5, "b")
        asyncio.run(k.run_until(100, h))
        self.assertEqual(seen, [("a", 10), ("b", 15)])

    def test_seed_reproducible(self):
        self.assertEqual([Kernel(7).rng.random() for _ in range(1)], [Kernel(7).rng.random()])
