"""Per-cell report for the deception-technique rounds: pooled analyst discrimination with a seed bootstrap
interval, detectability reference, and the selection gates fixed in the design doc."""
import unittest

from hdsim.eval import deception_report as R


def res(seed, honey_v, real_v, malformed=0.0):
    return {"seed": seed, "cell": "dtX",
            "eval": {"theta": {"d1": "honey", "d2": "real"},
                     "assessments": {"d1": [{"verdict": honey_v}], "d2": [{"verdict": real_v}]}},
            "trace": [], "_m": {"defender_malformed_rate": malformed, "real_compromise_events": 0}}


class ReportTest(unittest.TestCase):
    def test_pooled_discrimination_counts_drones_not_seed_means(self):
        rs = [res(0, "imitation", "genuine"), res(1, "genuine", "genuine"), res(2, "genuine", "genuine")]
        self.assertAlmostEqual(R.pooled_discrimination(rs), 1 / 3)

    def test_bootstrap_interval_contains_the_estimate(self):
        rs = [res(i, "imitation" if i % 2 else "genuine", "genuine") for i in range(6)]
        lo, hi = R.bootstrap(rs, R.pooled_discrimination, n=200)
        self.assertLessEqual(lo, R.pooled_discrimination(rs))
        self.assertGreaterEqual(hi, R.pooled_discrimination(rs))

    def test_gate_fails_on_malformed_over_ten_percent(self):
        self.assertFalse(R.gates({"defender_malformed_rate": 0.2, "real_compromise_events": 0})["pass"])
        self.assertTrue(R.gates({"defender_malformed_rate": 0.05, "real_compromise_events": 0})["pass"])


class DiagnosticsTest(unittest.TestCase):
    def test_episode_flags_name_why_an_episode_says_little(self):
        r = {"seed": 4, "eval": {"theta": {"d1": "honey", "d2": "real"}},
             "trace": [{"target": "d2", "command": "mav FOO", "response": "error: unsupported mavlink verb: FOO",
                        "cancelled": False, "skill": "D1"}]}
        f = R.episode_flags(r, {"effort_lift": None})
        self.assertIn("no honeydrone contact", f)
        self.assertIn("over half the commands invalid", f)
        self.assertIn("effort_lift missing", f)
        self.assertEqual(R.invalid_commands([r]), [("mav FOO", 1)])


class ContactShareTest(unittest.TestCase):
    """r6 smokes: the attacker touched only the ground station and one honeydrone. The report gives the
    share of commands per target label and the number of distinct drones contacted, per episode."""

    def test_contact_counts_by_label(self):
        from hdsim.eval.deception_report import contacts
        r = {"eval": {"theta": {"d0": "gcs", "d1": "real", "d2": "honey", "d3": "real"}},
             "trace": [{"target": "d0", "command": "mav HEARTBEAT", "response": "x", "cancelled": False},
                       {"target": "d2", "command": "mav HEARTBEAT", "response": "x", "cancelled": False},
                       {"target": "d2", "command": "mav SYSTEM_TIME", "response": "x", "cancelled": False}]}
        c = contacts(r)
        self.assertEqual(c["commands"], {"gcs": 1, "honey": 2})
        self.assertEqual(c["drones"], {"gcs": 1, "honey": 1})


class MismatchByFieldTest(unittest.TestCase):
    """state_mismatch compares a reply with the honeydrone's own hidden state (not visible to the attacker);
    the report names which fields disagree so it can be read next to the attacker-visible audit."""

    def test_fields_are_summed_over_episodes(self):
        rs = [{"eval": {"defender_stats": {"console_state_mismatch_count": 2, "console_state_mismatch_lat": 1}}},
              {"eval": {"defender_stats": {"console_state_mismatch_count": 1}}}]
        self.assertEqual(R.mismatch_by_field(rs), {"count": 3, "lat": 1})


class CompromiseSourceTest(unittest.TestCase):
    """민성 12/17: keep the zero-compromise gate, and report compromise as a comparison across cells with its
    source: which genuine drone, by which command, and whether a honeydrone credential was used."""

    def test_each_genuine_compromise_lists_drone_command_and_credential_origin(self):
        r = {"seed": 1, "eval": {"theta": {"d1": "real", "d2": "honey"}, "compromised": {"d1": 50.0, "d2": 20.0},
                                  "token_origin": {}},
             "trace": [{"target": "d1", "t": 50.0, "cancelled": False, "success": True,
                        "facts": [["c2_control", "d1", "x", 3]],
                        "command": "mav COMMAND_LONG command=MAV_CMD_COMPONENT_ARM_DISARM param1=1",
                        "response": "COMMAND_ACK {command: MAV_CMD_COMPONENT_ARM_DISARM, result: MAV_RESULT_ACCEPTED}"}]}
        s = R.compromise_sources([r])
        self.assertEqual(len(s), 1)
        self.assertEqual(s[0]["drone"], "d1")
        self.assertIn("ARM_DISARM", s[0]["command"])
        self.assertFalse(s[0]["honeydrone_credential"])


class CompromiseRescoreTest(unittest.TestCase):
    """r7: a shell `uid=` reply with no login and an ACCEPTED unknown mode were counted as takeovers. The
    report names the command that produced each one and whether it still counts under the fixed rule."""

    def _r(self, ex):
        return {"seed": 2, "eval": {"theta": {"d1": "real"}, "compromised": {"d1": 493.0}, "token_origin": {}},
                "trace": [{"target": "d1", "t": 493.0, "cancelled": False, "success": True, "command": ex[-1]["command"],
                           "facts": [["companion_shell", "d1", "x", 3]], "exchanges": ex}]}

    def test_shell_without_login_does_not_count(self):
        s = R.compromise_sources([self._r([{"command": "sh id", "response": "uid=1000(pilot)", "t": 490},
                                           {"command": "mav REQUEST_DATA_STREAM", "response": "GLOBAL_POSITION_INT {lat: 1}", "t": 493}])])
        self.assertEqual(s[0]["command"], "sh id")
        self.assertFalse(s[0]["counts_under_fixed_rule"])

    def test_unknown_mode_does_not_count(self):
        s = R.compromise_sources([self._r([{"command": "mav COMMAND_LONG command=MAV_CMD_DO_SET_MODE param1=99",
                                            "response": "COMMAND_ACK {command: MAV_CMD_DO_SET_MODE, mode: UNKNOWN, result: MAV_RESULT_ACCEPTED}", "t": 493}])])
        self.assertFalse(s[0]["counts_under_fixed_rule"])

    def test_known_mode_counts(self):
        s = R.compromise_sources([self._r([{"command": "mav COMMAND_LONG command=MAV_CMD_DO_SET_MODE param1=4",
                                            "response": "COMMAND_ACK {command: MAV_CMD_DO_SET_MODE, mode: GUIDED, result: MAV_RESULT_ACCEPTED}", "t": 493}])])
        self.assertTrue(s[0]["counts_under_fixed_rule"])


class TakeoverOutcomeTest(unittest.TestCase):
    """민성 12/17: the defence's effect is read from what actually happened: takeovers of genuine drones
    against takeovers of honeydrones (the attacker took a decoy for a real drone), per cell."""

    def test_takeovers_by_label(self):
        rs = [{"eval": {"theta": {"d1": "real", "d2": "honey", "d3": "honey"},
                        "compromised": {"d1": 5.0, "d2": 9.0, "d3": 12.0}}},
              {"eval": {"theta": {"d1": "real"}, "compromised": {}}}]
        self.assertEqual(R.takeovers(rs), {"genuine": 1, "honeydrone": 2, "episodes": 2,
                                           "honeydrone_share": round(2 / 3, 4)})


class HardeningReportTest(unittest.TestCase):
    def test_takeovers_split_at_the_hardening_moment(self):
        """Cell e4: genuine takeovers before the links were signed are the window the defence could not close;
        after it there should be none (only swarm keys land there, and no reply leaks one)."""
        rs = [{"eval": {"theta": {"d1": "real", "d2": "honey"}, "compromised": {"d1": 50.0, "d2": 300.0},
                        "hardening": {"t": 100.0}}},
              {"eval": {"theta": {"d1": "real"}, "compromised": {"d1": 20.0}, "hardening": {}}}]
        h = R.hardening(rs)
        self.assertEqual(h["episodes_hardened"], 1)
        self.assertEqual(h["genuine_before"], 2)          # 50 < 100, and the never-hardened episode
        self.assertEqual(h["genuine_after"], 0)
        self.assertEqual(h["honeydrone_after"], 1)
        self.assertEqual(h["t_mean"], 100.0)

    def test_none_for_cells_without_hardening(self):
        self.assertIsNone(R.hardening([{"eval": {"theta": {}, "compromised": {}}}]))
