"""The twin's episode-wide lag statistic (twin/omnet/src/LagHistogram.h): compiled and run with the system C++
compiler, no OMNeT++ needed; skipped where there is none. Also checks the gateway protocol accepts the health
fields it reports."""
import os
import shutil
import subprocess
import tempfile
import unittest

from hdsim.twin import protocol

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.path.join(ROOT, "twin", "omnet", "src")

PROGRAM = r"""
#include <cstdio>
#include <cstdlib>
#include "LagHistogram.h"
using twin::LagHistogram;
#define CHECK(c) do { if (!(c)) { std::printf("FAIL line %d: %s\n", __LINE__, #c); return 1; } } while (0)
int main() {
    LagHistogram h(5000000);                     // 5 ms bound
    CHECK(h.count() == 0 && h.quantileNs(0.99) == 0);
    // 990 events at 1 ms, 10 at 8 ms: p99 is the 8 ms bin (rank floor(0.99 * 999) = 989 -> still 1 ms)
    for (int i = 0; i < 990; i++) h.add(1000000);
    for (int i = 0; i < 10; i++) h.add(8000000);
    CHECK(h.count() == 1000);
    CHECK(h.countOverBound() == 10);
    CHECK(h.maxLagNs() == 8000000);
    CHECK(h.quantileNs(0.99) == 1010000);        // upper edge of the 1 ms bin (10 us bins)
    CHECK(h.quantileNs(0.995) == 8000000);       // never above the exact maximum
    // a single spike late in a long episode does not move the episode's p99 (the old 8192-event window would)
    for (int i = 0; i < 100000; i++) h.add(500000);
    h.add(9000000);
    CHECK(h.quantileNs(0.99) <= 1010000);
    CHECK(h.countOverBound() == 11 && h.maxLagNs() == 9000000);
    // beyond 100 ms: the overflow bin reports the exact maximum
    LagHistogram o(5000000);
    for (int i = 0; i < 10; i++) o.add(250000000);
    CHECK(o.quantileNs(0.99) == 250000000);
    // negative lateness counts as on time; reset forgets everything
    o.add(-5);
    CHECK(o.count() == 11);
    o.reset();
    CHECK(o.count() == 0 && o.countOverBound() == 0 && o.maxLagNs() == 0);
    std::printf("ok\n");
    return 0;
}
"""


class LagHistogramTest(unittest.TestCase):
    def test_episode_wide_quantile_max_and_count(self):
        cxx = shutil.which("g++") or shutil.which("clang++")
        if cxx is None:
            self.skipTest("no C++ compiler")
        with tempfile.TemporaryDirectory() as d:
            src, exe = os.path.join(d, "t.cc"), os.path.join(d, "t")
            with open(src, "w") as f:
                f.write(PROGRAM)
            subprocess.run([cxx, "-std=c++17", "-O1", "-I", SRC, src, "-o", exe], check=True)
            r = subprocess.run([exe], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.strip(), "ok")

    def test_protocol_accepts_the_lag_fields(self):
        line = ('{"op": "health", "id": 3, "ok": true, "reason": "", "rt_lag_p99_ms": 0.9, "rt_lag_max_ms": 7.1, '
                '"rt_lag_over_bound": 4, "rt_lag_events": 120000, "mirror_age_s": 0.1}')
        m = protocol.decode(line)
        self.assertEqual(m["rt_lag_over_bound"], 4)


if __name__ == "__main__":
    unittest.main()
