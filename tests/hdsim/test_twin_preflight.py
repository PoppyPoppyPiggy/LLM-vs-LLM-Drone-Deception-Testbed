"""Preflight gate for twin episodes: every check named, any failure stops the round with its reason."""
import unittest

from hdsim.twin.mirror import Mirror
from hdsim.twin.preflight import Limits, check


def _ready_mirror(sysids, t=10.0, n_params=3):
    m = Mirror()
    for s in sysids:
        m.ingest(s, "HEARTBEAT", {"type": 13, "autopilot": 3}, t - 0.2)
        m.ingest(s, "AUTOPILOT_VERSION", {"flight_sw_version": 0x04040400}, t - 5)
        for i in range(n_params):
            m.ingest(s, "PARAM_VALUE", {"param_id": f"P{i}", "param_value": 1.0, "param_count": n_params}, t - 4)
    return m


HEALTHY = {"ok": True, "rt_lag_p99_ms": 1.2, "mirror_age_s": 0.3}


class PreflightTest(unittest.TestCase):
    def test_all_ready_passes(self):
        ok, reasons = check(_ready_mirror([1, 2, 3]), [1, 2, 3], 10.0, HEALTHY, disk_free_gb=60, ollama_ok=True,
                            formation_ok=True)
        self.assertTrue(ok, reasons)
        self.assertEqual(reasons, [])

    def test_missing_heartbeat_names_the_drone(self):
        ok, reasons = check(_ready_mirror([1, 2]), [1, 2, 3], 10.0, HEALTHY, 60, True, True)
        self.assertFalse(ok)
        self.assertTrue(any("sysid 3" in r and "heartbeat" in r for r in reasons), reasons)

    def test_incomplete_parameter_table_fails(self):
        m = _ready_mirror([1])
        m.ingest(2, "HEARTBEAT", {"type": 13}, 9.9)
        m.ingest(2, "PARAM_VALUE", {"param_id": "P0", "param_value": 1.0, "param_count": 5}, 9.0)
        ok, reasons = check(m, [1, 2], 10.0, HEALTHY, 60, True, True)
        self.assertFalse(ok)
        self.assertTrue(any("sysid 2" in r and "parameter" in r for r in reasons), reasons)

    def test_twin_lag_over_bound_fails(self):
        ok, reasons = check(_ready_mirror([1]), [1], 10.0, dict(HEALTHY, rt_lag_p99_ms=7.5), 60, True, True)
        self.assertFalse(ok)
        self.assertTrue(any("lag" in r for r in reasons), reasons)

    def test_stale_mirror_disk_ollama_formation_each_reported(self):
        m = _ready_mirror([1], t=5.0)                      # last message at 4.8, checked at 10 → stale
        ok, reasons = check(m, [1], 10.0, HEALTHY, disk_free_gb=12, ollama_ok=False, formation_ok=False,
                            limits=Limits())
        self.assertFalse(ok)
        text = " | ".join(reasons)
        for word in ("stale", "disk", "Ollama", "formation"):
            self.assertIn(word, text)

    def test_unhealthy_twin_reason_passed_on(self):
        ok, reasons = check(_ready_mirror([1]), [1], 10.0, {"ok": False, "reason": "INET not running"}, 60, True,
                            True)
        self.assertFalse(ok)
        self.assertTrue(any("INET not running" in r for r in reasons), reasons)


if __name__ == "__main__":
    unittest.main()
