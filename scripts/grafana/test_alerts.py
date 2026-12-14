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

if __name__ == "__main__":
    unittest.main()
