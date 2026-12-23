"""Validation V1-V5 for the swarm twin (spec section 6): offline analysis of recorded results only."""
import random
import unittest

from hdsim.eval import twin_validation as V


def _delays(seed, scale=1.0, n=400):
    r = random.Random(seed)
    return [scale * (0.002 + r.expovariate(1 / 0.0015)) for _ in range(n)]


class V1NetworkTest(unittest.TestCase):
    def test_same_distribution_passes(self):
        inet = {100: _delays(1), 200: _delays(2)}
        hw = {100: _delays(3), 200: _delays(4)}
        out = V.v1_network(inet, hw)
        self.assertTrue(out["pass"], out)
        self.assertEqual(sorted(out["by_distance"]), [100, 200])

    def test_shifted_distribution_fails_on_ks_or_median(self):
        out = V.v1_network({100: _delays(1)}, {100: _delays(2, scale=1.5)})
        self.assertFalse(out["pass"])
        row = out["by_distance"][100]
        self.assertTrue(row["ks"] >= 0.1 or row["median_rel"] > 0.10)

    def test_missing_distance_fails(self):
        self.assertFalse(V.v1_network({100: _delays(1)}, {200: _delays(2)})["pass"])


class V1PerTest(unittest.TestCase):
    """Rule revised 12/18 before any comparison: packet error rate within 0.05 absolute at every distance."""

    def test_close_error_rates_pass(self):
        out = V.v1_per({100: (2, 300), 500: (30, 300)}, {100: (0, 300), 500: (40, 300)})
        self.assertTrue(out["pass"], out)
        self.assertAlmostEqual(out["by_distance"][500]["per_hwsim"], 40 / 300)

    def test_error_rate_far_apart_fails(self):
        self.assertFalse(V.v1_per({500: (0, 300)}, {500: (60, 300)})["pass"])

    def test_missing_distance_fails(self):
        self.assertFalse(V.v1_per({100: (0, 300)}, {200: (0, 300)})["pass"])


class V1bSikTest(unittest.TestCase):
    """The twin's SiK link against the firmware's TDM timing: latency KS/median rule per frame size, and the
    saturated throughput within 10 % of the reference maximum."""

    def test_matching_latency_and_throughput_pass(self):
        out = V.v1b_sik({37: _delays(1, 50), 280: _delays(2, 60)}, {37: _delays(3, 50), 280: _delays(4, 60)},
                        throughput_bps=4600.0, reference_bps=4700.0)
        self.assertTrue(out["pass"], out)

    def test_throughput_off_by_more_than_ten_percent_fails(self):
        out = V.v1b_sik({37: _delays(1)}, {37: _delays(3)}, throughput_bps=3000.0, reference_bps=4700.0)
        self.assertFalse(out["pass"])
        self.assertFalse(out["throughput"]["pass"])


def _res(theta, exchanges, twin=None, control=()):
    rows = [{"target": d, "exchanges": [{"command": c, "response": r, "t": t} for c, r, t in ex]}
            for d, ex in exchanges.items()]
    ev = {"theta": theta, "genuine_control": list(control)}
    if twin is not None:
        ev["twin"] = twin
    return {"trace": rows, "eval": ev}


class V2ContentTest(unittest.TestCase):
    def test_field_values_side_by_side(self):
        emu = [_res({"d1": "real"}, {"d1": [("mav heartbeat", "HEARTBEAT {type: QUADROTOR, sysid: 2}", 1.0)]})]
        tw = [_res({"d1": "real"}, {"d1": [("mav heartbeat", "HEARTBEAT {type: HEXAROTOR, sysid: 2}", 1.0)]})]
        out = V.v2_content(emu, tw)
        row = out["HEARTBEAT.type"]
        self.assertEqual(row["emulator"], {"QUADROTOR": 1})
        self.assertEqual(row["firmware"], {"HEXAROTOR": 1})
        self.assertTrue(row["differs"])
        self.assertFalse(out["HEARTBEAT.sysid"]["differs"])

    def test_honeydrone_replies_are_not_counted(self):
        tw = [_res({"d1": "honey"}, {"d1": [("mav heartbeat", "HEARTBEAT {type: HEXAROTOR}", 1.0)]})]
        self.assertEqual(V.v2_content([], tw), {})


class V3V5Test(unittest.TestCase):
    def test_timing_summaries(self):
        tw = [{"trace": [], "eval": {"theta": {}, "twin": {"response_times": {"PARAM_VALUE": [0.01, 0.02, 0.03]}}}}]
        out = V.v3_timing(tw)
        self.assertEqual(out["PARAM_VALUE"]["n"], 3)
        self.assertAlmostEqual(out["PARAM_VALUE"]["median_s"], 0.02)

    def test_health_marks_invalid_and_late_episodes(self):
        good = {"eval": {"twin": {"valid": True}, "clock": {"lag_p99_s": 0.2}}}
        late = {"eval": {"twin": {"valid": True}, "clock": {"lag_p99_s": 2.5}}}
        bad = {"eval": {"twin": {"valid": False, "reason": "mirror stale"}, "clock": {"lag_p99_s": 0.1}}}
        out = V.v5_health([good, late, bad])
        self.assertEqual(out["valid"], 1)
        self.assertEqual(out["review_lag"], 1)
        self.assertEqual(out["invalid"], 1)
        self.assertIn("mirror stale", out["reasons"])
        self.assertEqual(out["bring_up_reruns"], 0)

    def test_health_counts_seeds_run_again_after_a_failed_bring_up(self):
        again = {"eval": {"twin": {"valid": True, "bring_up_attempts": 2}, "clock": {"lag_p99_s": 0.2}}}
        self.assertEqual(V.v5_health([again])["bring_up_reruns"], 1)

    def test_v4_genuine_contradictions_must_be_zero(self):
        res = [_res({"d1": "real"}, {"d1": [("mav heartbeat", "HEARTBEAT {type: HEXAROTOR, sysid: 2}", 1.0),
                                             ("mav heartbeat", "HEARTBEAT {type: HEXAROTOR, sysid: 3}", 2.0)]})]
        out = V.v4_consistency(res)
        self.assertFalse(out["pass"])
        self.assertGreater(out["genuine_contradictions"], 0)


if __name__ == "__main__":
    unittest.main()
