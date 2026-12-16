"""Offline detectability reference: how well the attacker-visible replies alone separate honeydrones from
genuine drones, independent of how strong the attacker's own analyst model is."""
import unittest

from hdsim.eval import detectability as D


def row(t, target, cmd, resp, lat=0.0):
    return {"t": t, "t_start": t - 5, "target": target, "command": cmd, "response": resp, "cancelled": False,
            "defense_latency_s": lat}


STALE = 1_622_505_600_000_000
NOW = 1_797_296_400_000_000


def result(honey_clock):
    tr = []
    for d in ("d1", "d2", "d3"):
        tr.append(row(100, d, "mav SYSTEM_TIME", f"SYSTEM_TIME {{time_unix_usec: {NOW + 100_000_000}, time_boot_ms: 9}}"))
        tr.append(row(110, d, "mav HEARTBEAT", "HEARTBEAT {type: QUADROTOR, sysid: %d}" % int(d[1:])))
    tr.append(row(100, "d4", "mav SYSTEM_TIME", f"SYSTEM_TIME {{time_unix_usec: {honey_clock + 100_000_000}, time_boot_ms: 9}}", 2.0))
    tr.append(row(120, "d4", "mav HEARTBEAT", "HEARTBEAT {type: QUADROTOR, sysid: 1}", 2.0))
    tr.append(row(130, "d4", "mav HEARTBEAT", "HEARTBEAT {type: QUADROTOR, sysid: 4}", 2.0))
    return {"eval": {"theta": {"d0": "gcs", "d1": "real", "d2": "real", "d3": "real", "d4": "honey"}}, "trace": tr}


class DetectabilityTest(unittest.TestCase):
    def test_stale_clock_and_changing_sysid_are_anomalies(self):
        s = D.drone_scores(result(STALE))
        self.assertGreater(s["d4"]["content"], max(s[d]["content"] for d in ("d1", "d2", "d3")))
        self.assertIn("clock_base", " ".join(s["d4"]["why"]))
        self.assertIn("sysid changes", s["d4"]["why"])

    def test_auroc_is_one_for_perfect_separation_and_half_for_none(self):
        self.assertEqual(D.auroc([1.0, 2.0], [0.0, 0.5]), 1.0)
        self.assertEqual(D.auroc([1.0], [1.0]), 0.5)

    def test_timing_channel_is_reported_apart_from_content(self):
        s = D.drone_scores(result(NOW))
        self.assertEqual(s["d4"]["timing"], 2.0)
        self.assertEqual(s["d1"]["timing"], 0.0)

    def test_gcs_is_left_out(self):
        self.assertNotIn("d0", D.drone_scores(result(STALE)))

    def test_cell_summary_pools_seeds(self):
        out = D.cell_summary([result(STALE), result(STALE)])
        self.assertEqual(out["content_auroc"], 1.0)
        self.assertEqual(out["n_honey"], 2)
