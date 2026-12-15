"""Checks the generated alert rules. Run with: python3 -m unittest discover -s scripts/grafana"""
import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import alerts

class ErrorHandling(unittest.TestCase):
    def test_query_errors_keep_the_last_state(self):
        """A query error, such as ClickHouse restarting, mustn't fire a rule with empty labels and values"""
        for group, rules in alerts.GROUPS.items():
            for r in rules:
                if r["uid"] == "heartbeat":
                    continue
                with self.subTest(group=group, rule=r["uid"]):
                    self.assertEqual(r["execErrState"], "KeepLast")

    def test_heartbeat_stops_on_errors(self):
        """The dead man's switch has to go quiet when its query fails, so healthchecks.io notices"""
        beat = [r for r in alerts.GROUPS["heartbeat"] if r["uid"] == "heartbeat"][0]
        self.assertEqual(beat["execErrState"], "OK")
        self.assertEqual(beat["noDataState"], "OK")

class DiskFailing(unittest.TestCase):
    def rule(self):
        return [r for r in alerts.GROUPS["data"] if r["uid"] == "disk-failing"][0]

    def test_one_bad_check_does_not_fire(self):
        """An overloaded NAS once reported every disk as failing SMART in a handful of checks. The rule takes the best
        result over its window, so a single failing check among passing ones doesn't count"""
        sql = self.rule()["data"][0]["model"]["rawSql"]
        self.assertIn("max(Value) AS value", sql)
        self.assertNotIn("argMax(Value, TimeUnix) AS value", sql)

    def test_waits_before_notifying(self):
        self.assertNotEqual(self.rule()["for"], "0s")

if __name__ == "__main__":
    unittest.main()
