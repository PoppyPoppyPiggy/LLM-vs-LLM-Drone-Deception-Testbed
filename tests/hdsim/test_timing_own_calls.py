"""In real-time cells handlers run concurrently: a handler's think time counts only the LLM calls it made."""
import asyncio
import unittest

from hdsim import timing


class OwnCallsTest(unittest.TestCase):
    def test_calls_of_other_concurrent_handlers_are_not_charged(self):
        calls = []

        async def worker(name, ms):
            calls.append({"latency_ms": ms, "task": timing.task_tag()})
            await asyncio.sleep(0)
            return [c["latency_ms"] for c in timing.own(calls)]

        async def go():
            return await asyncio.gather(worker("a", 1000.0), worker("b", 3000.0))
        a, b = asyncio.run(go())
        self.assertEqual(a, [1000.0])
        self.assertEqual(b, [3000.0])

    def test_calls_without_a_task_tag_still_count(self):
        self.assertEqual(len(timing.own([{"latency_ms": 5.0}])), 1)


if __name__ == "__main__":
    unittest.main()
