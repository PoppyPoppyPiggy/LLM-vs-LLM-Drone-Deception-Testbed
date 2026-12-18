"""Real-time kernel for twin cells (spec section 5): events fire at their wall time, handlers run concurrently,
and each handler sees its own event time as `now`, so the episode logic is the same as in discrete-event mode."""
import asyncio
import time
import unittest

from hdsim.kernel import Kernel

SCALE = 50.0          # 1 wall second = 50 simulated seconds, so the tests stay fast


def _run(k, t_end, handler):
    asyncio.run(k.run_until(t_end, handler))


class LateSummaryTest(unittest.TestCase):
    def test_late_events_grouped_by_the_handler_that_caused_them(self):
        from hdsim.kernel import late_summary
        ev = [(10.0, "reply", "action", 2.0), (20.0, "reply", "action", 5.0), (30.0, "plan", "observe", 1.0)]
        out = late_summary(ev, top=2)
        self.assertEqual(out["by_handler"], {"action": {"n": 2, "max_s": 5.0, "sum_s": 7.0},
                                             "observe": {"n": 1, "max_s": 1.0, "sum_s": 1.0}})
        self.assertEqual(out["worst"], [{"t": 20.0, "kind": "reply", "by": "action", "late_s": 5.0},
                                        {"t": 10.0, "kind": "reply", "by": "action", "late_s": 2.0}])


class RealtimeKernelTest(unittest.TestCase):
    def test_lag_split_into_scheduled_late_and_loop_delay(self):
        """A handler that schedules its follow-up at its own event time after unmeasured work puts that event in
        the past: that part of the lag is the schedule's, not the loop's, and is reported apart."""
        k = Kernel(0, realtime=True, scale=SCALE)

        async def h(ev):
            if ev.kind == "first":
                await asyncio.sleep(10.0 / SCALE)     # 10 simulated s of work not added to the schedule
                k.schedule(0.0, "second")

        k.schedule(1.0, "first")
        _run(k, 30.0, h)
        self.assertEqual(len(k.lags), 2)
        self.assertEqual(len(k.late_at_schedule), 2)
        self.assertGreater(k.late_at_schedule[1], 9.0)
        self.assertLess(k.lags[1], 3.0)                # the event happens when it really can, not in the past
        self.assertEqual(k.late_at_schedule[0], 0.0)
        # each late event is named, so a report can say which handler's unmeasured work made it late
        self.assertEqual([(kind, by, late >= 9.0) for _, kind, by, late in k.late_events],
                         [("second", "first", True)])

    def test_event_scheduled_in_the_past_carries_the_real_time(self):
        k = Kernel(0, realtime=True, scale=SCALE)
        seen = []

        async def h(ev):
            seen.append((ev.kind, ev.time))
            if ev.kind == "first":
                await asyncio.sleep(10.0 / SCALE)
                k.schedule(0.0, "second")

        k.schedule(1.0, "first")
        _run(k, 30.0, h)
        self.assertGreater(dict(seen)["second"], 10.0)

    def test_events_fire_at_their_wall_time(self):
        k = Kernel(0, realtime=True, scale=SCALE)
        seen = []
        t0 = time.monotonic()

        async def h(ev):
            seen.append((ev.time, (time.monotonic() - t0) * SCALE))

        k.schedule(5.0, "a"); k.schedule(20.0, "b")
        _run(k, 30.0, h)
        self.assertEqual([round(t) for t, _ in seen], [5, 20])
        for t, wall in seen:
            self.assertGreaterEqual(wall, t - 0.5)
            self.assertLess(wall - t, 3.0)          # within 3 simulated s (60 ms wall)

    def test_slow_handler_does_not_hold_back_other_events(self):
        k = Kernel(0, realtime=True, scale=SCALE)
        done = {}
        t0 = time.monotonic()

        async def h(ev):
            if ev.kind == "slow":
                await asyncio.sleep(20.0 / SCALE)    # a 20 s model call
            done[ev.kind] = (time.monotonic() - t0) * SCALE

        k.schedule(1.0, "slow"); k.schedule(3.0, "fast")
        _run(k, 30.0, h)
        self.assertLess(done["fast"], 8.0)
        self.assertGreater(done["slow"], 20.0)

    def test_handler_sees_its_own_event_time_and_schedules_from_it(self):
        k = Kernel(0, realtime=True, scale=SCALE)
        seen = []

        async def h(ev):
            seen.append((ev.kind, k.now))
            if ev.kind == "a":
                await asyncio.sleep(2.0 / SCALE)
                self.assertEqual(k.now, ev.time)           # unchanged by events handled meanwhile
                k.schedule(4.0, "a_done")                  # 4 s after the event, as in discrete-event mode
        k.schedule(1.0, "a"); k.schedule(2.0, "b")
        _run(k, 20.0, h)
        self.assertEqual([x for x, _ in seen], ["a", "b", "a_done"])
        self.assertAlmostEqual(dict(seen)["a_done"], 5.0, places=6)

    def test_lag_is_recorded(self):
        k = Kernel(0, realtime=True, scale=SCALE)

        async def h(ev):
            pass
        for i in range(5):
            k.schedule(float(i + 1), "x")
        _run(k, 10.0, h)
        self.assertEqual(len(k.lags), 5)
        self.assertTrue(all(l >= -0.5 for l in k.lags))

    def test_stop_ends_the_run(self):
        k = Kernel(0, realtime=True, scale=SCALE)
        stop = {"v": False}

        async def h(ev):
            stop["v"] = True
        k.schedule(1.0, "x"); k.schedule(100.0, "late")
        asyncio.run(k.run_until(200.0, h, stop=lambda: stop["v"]))
        self.assertLess(k.now, 50.0)

    def test_handler_error_ends_the_run(self):
        k = Kernel(0, realtime=True, scale=SCALE)

        async def h(ev):
            raise RuntimeError("boom")
        k.schedule(1.0, "x")
        with self.assertRaises(RuntimeError):
            _run(k, 10.0, h)

    def test_discrete_mode_unchanged(self):
        k = Kernel(0)
        order = []

        async def h(ev):
            order.append((ev.kind, k.now))
        k.schedule(3.0, "b"); k.schedule(1.0, "a")
        _run(k, 10.0, h)
        self.assertEqual(order, [("a", 1.0), ("b", 3.0)])
        self.assertEqual(k.now, 10.0)


if __name__ == "__main__":
    unittest.main()
