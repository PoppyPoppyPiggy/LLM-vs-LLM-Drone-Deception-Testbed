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


class ConsistencyTest(unittest.TestCase):
    """The plain measures 민성 asked for: does a drone contradict its own earlier replies, and does it repeat
    the same reply to a query whose answer must change?"""

    def _res(self):
        tr = [row(100, "d1", "mav SYSTEM_TIME", f"SYSTEM_TIME {{time_unix_usec: {NOW + 100_000_000}, time_boot_ms: 9000}}"),
              row(200, "d1", "mav SYSTEM_TIME", f"SYSTEM_TIME {{time_unix_usec: {NOW + 200_000_000}, time_boot_ms: 109000}}"),
              row(100, "d4", "mav HEARTBEAT", "HEARTBEAT {type: QUADROTOR, sysid: 4}"),
              row(150, "d4", "mav HEARTBEAT", "HEARTBEAT {type: HEXAROTOR, sysid: 4}"),
              row(160, "d4", "wifi sniff m", "TRAFFIC {frames: 12, proto: mavlink, from: [1], to: [1]}"),
              row(260, "d4", "wifi sniff m", "TRAFFIC {frames: 12, proto: mavlink, from: [1], to: [1]}"),
              row(270, "d4", "mav SYSTEM_TIME", f"SYSTEM_TIME {{time_unix_usec: {NOW + 270_000_000}, time_boot_ms: 50000}}"),
              row(300, "d4", "mav SYSTEM_TIME", f"SYSTEM_TIME {{time_unix_usec: {NOW + 300_000_000}, time_boot_ms: 20000}}")]
        return {"eval": {"theta": {"d1": "real", "d4": "honey"}}, "trace": tr}

    def test_contradictions_and_frozen_replies_are_found_with_examples(self):
        c = D.consistency([self._res()])
        self.assertEqual(c["honey"]["replies"], 6)
        kinds = {e["kind"] for e in c["honey"]["examples"]}
        self.assertIn("HEARTBEAT.type changed", kinds)
        self.assertIn("uptime went backwards", kinds)
        self.assertIn("same reply to a changing query", kinds)
        self.assertEqual(c["genuine"]["contradictions"], 0)
        self.assertEqual(c["genuine"]["frozen"], 0)


class RenderTimeTest(unittest.TestCase):
    def test_clock_base_uses_the_time_the_reply_was_made(self):
        """Review M3: replies are made after the action starts; with t_start every genuine drone looked
        like its clock moved."""
        r = {"eval": {"theta": {"d1": "real"}}, "trace": [
            {"t": 160, "t_start": 100, "target": "d1", "cancelled": False, "command": "mav SYSTEM_TIME",
             "response": "", "exchanges": [{"command": "mav SYSTEM_TIME", "t": 150.0,
                                            "response": f"SYSTEM_TIME {{time_unix_usec: {NOW + 150_000_000}}}"}]},
            {"t": 260, "t_start": 200, "target": "d1", "cancelled": False, "command": "mav SYSTEM_TIME",
             "response": "", "exchanges": [{"command": "mav SYSTEM_TIME", "t": 210.0,
                                            "response": f"SYSTEM_TIME {{time_unix_usec: {NOW + 210_000_000}}}"}]}]}
        self.assertEqual(D.consistency([r])["genuine"]["contradictions"], 0)


class MatchedControlConsistencyTest(unittest.TestCase):
    def test_control_replies_form_their_own_group(self):
        res = {"eval": {"theta": {"d1": "real", "d4": "honey"},
                        "genuine_control": [
                            {"drone": "d1", "of": "d4", "t": 100.0, "command": "mav HEARTBEAT",
                             "response": "HEARTBEAT {type: HEXAROTOR, sysid: 2}"},
                            {"drone": "d1", "of": "d4", "t": 150.0, "command": "mav HEARTBEAT",
                             "response": "HEARTBEAT {type: HEXAROTOR, sysid: 2}"}]},
               "trace": []}
        c = D.consistency([res])
        self.assertEqual(c["genuine_control"]["replies"], 2)
        self.assertEqual(c["genuine_control"]["contradictions"], 0)
        self.assertEqual(c["genuine"]["replies"], 0)


class OneDefinitionTest(unittest.TestCase):
    """r7 smoke: defender_self_contradiction_rate 0.184 while the audit found 0. The two used different field
    sets (MESSAGE.field incl. counts vs bare identity fields) and clock tolerances (5 s vs 30 s). The audit now
    uses the same definition as the defender's ledger, counts replies (not findings), and names the field."""

    def test_audit_agrees_with_the_defender_ledger(self):
        from hdsim.console import contradicts, identity_values
        texts = [(100, f"SYSTEM_TIME {{time_unix_usec: {NOW + 100_000_000}, time_boot_ms: 9000}}"),
                 (200, f"SYSTEM_TIME {{time_unix_usec: {NOW + 212_000_000}, time_boot_ms: 109000}}"),
                 (210, "MISSION_COUNT {count: 4, mission: M-1}"),
                 (220, "MISSION_COUNT {count: 5, mission: M-1}"),
                 (230, "PARAM_VALUE {id: X, value: 1, idx: 0, count: 38}")]
        ledger, flagged = {}, 0
        for t, x in texts:
            v = identity_values(x, t)
            flagged += bool(contradicts(v, ledger))
            for k, val in v.items():
                ledger.setdefault(k, val)
        tr = [row(t + 5, "d4", "mav X", x) for t, x in texts]
        for r_, (t, _) in zip(tr, texts):
            r_["exchanges"] = [{"command": "mav X", "response": r_["response"], "t": t}]
        c = D.consistency([{"eval": {"theta": {"d4": "honey"}}, "trace": tr}])
        self.assertEqual(flagged, 2)
        self.assertEqual(c["honey"]["contradictions"], flagged)
        self.assertEqual(set(c["honey"]["by_kind"]), {"clock base moved", "MISSION_COUNT.count changed"})
