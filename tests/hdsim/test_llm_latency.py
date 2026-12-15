import asyncio
import unittest
from unittest import mock

from core import llm_client


class _Resp:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def raise_for_status(self):
        pass

    async def json(self):
        return {"message": {"content": '{"skill": "S1"}'}, "total_duration": 186_500_000}


class _Session:
    closed = False

    def post(self, url, json):
        return _Resp()


class LatencyClockTest(unittest.TestCase):
    def test_wall_clock_stepping_back_never_gives_negative_latency(self):
        c = llm_client.LLMClient("http://x")

        async def ensure(timeout):
            return _Session()
        c._ensure = ensure
        wall = iter([1000.0, 999.0, 999.0, 999.0])        # WSL clock corrected backwards mid-call
        with mock.patch.object(llm_client.time, "time", side_effect=lambda: next(wall, 999.0)):
            r = asyncio.run(c.chat("m", "s", "u"))
        self.assertFalse(r["_fallback"])
        self.assertGreaterEqual(r["_latency_ms"], 0.0)
        self.assertGreaterEqual(llm_client._CALLS[-1]["latency_ms"], 0.0)


if __name__ == "__main__":
    unittest.main()
