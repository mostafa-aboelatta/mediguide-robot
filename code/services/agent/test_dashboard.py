"""The nurses' station: check-in facts in columns, and the robot bar off the robot."""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "dashboard"))
import server  # noqa: E402


class CheckinFacts(unittest.TestCase):
    def test_old_checkins_get_their_facts_from_the_summary(self):
        row = {"summary": "Hello. This is Omar. Omar came with a companion. Reason for visit: back pain. "
                          "Duration: 3 days. Severity: 7 out of 10. Checked in by MediGuide at 02:40."}
        self.assertEqual(server._with_facts(row)["facts"],
                         {"complaint": "back pain", "duration": "3 days", "severity": "7 out of 10", "for_other": True})

    def test_saved_facts_win_and_missing_ones_stay_missing(self):
        row = {"summary": "Hello. I've brought a patient. Reason for visit: fever. Checked in by MediGuide at 03:00.",
               "facts": {"complaint": "high fever"}}
        self.assertEqual(server._with_facts(row)["facts"], {"complaint": "high fever"})

    def test_off_the_robot_the_robot_bar_is_hidden(self):
        old = server.ROBOT_STATE
        server.ROBOT_STATE = "http://127.0.0.1:9/state"      # nothing listens there
        try:
            self.assertEqual(server.robot_state(), {"ok": False})
        finally:
            server.ROBOT_STATE = old


if __name__ == "__main__":
    unittest.main()
