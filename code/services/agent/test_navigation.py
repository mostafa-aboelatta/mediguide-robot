"""Offline tests of the whole loop: camera -> chat -> drive -> arrival words -> home -> camera.

The robot is a small web server that answers like web_control.py on the Jetson, and the LLM is
faked, so nothing moves and no key or internet is needed. The chat window stays hidden.

Run from services/agent:  python -m unittest test_navigation -v
"""
import os
os.environ["DEBUG_LOG"] = "0"     # tests never write the real debug log
os.environ["USAGE_LIMITS"] = "0"   # fake requests come hundreds a second: no free-tier counting
import json
import os
import sys
import threading
import time
import tkinter as tk
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import navigation
import prompts
import records
import speech
from llm import config
from navigation import NavError, Navigator
from robot import Robot
from test_intake import fake_chat, form          # also points the records at a temp folder

import llm
import mediguide_demo
import visits

REAL_SLEEP = time.sleep
WINDOWS = []            # keeps closed windows alive: Tk crashes if another thread frees one


class FakeRobot:
    """GET /state, POST /room_go and /cancel, with the same answers as the Jetson's web_control.py."""

    def __init__(self):
        self.rooms = {"room1": [2.0, 1.0, 0.0], "room2": [4.0, 0.0, 1.5]}
        self.labels = {"room1": "Cardiology", "room2": "Internal Medicine", "room3": "Pediatrics"}
        self.ready, self.at, self.goal, self.goal_name = True, [0.0, 0.0, 0.0], None, None
        self.nav = "idle"
        self.goals, self.cancels = [], 0         # what it was asked to do
        self.outcomes = []                       # next results: reached / failed / stop / never / silent
        self.polls = 0
        self.drop = 0                            # this many requests get no answer
        robot = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, code, data):
                body = json.dumps(data).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def dropped(self):
                if robot.drop > 0:
                    robot.drop -= 1
                    self.close_connection = True
                    self.connection.close()
                    return True

            def do_GET(self):
                if not self.dropped():
                    self.reply(200, robot.state())

            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
                if self.dropped():
                    return
                if self.path == "/cancel":
                    robot.cancels += 1
                    robot.goal, robot.nav = None, "goal cancelled"
                    return self.reply(200, {})
                ok, msg = robot.room_go(data["name"])
                self.reply(200 if ok else 400, {"msg": msg})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def display(self, name):
        return self.labels.get(name) or name

    def room_go(self, name):
        spot = [0.0, 0.0, 0.0] if name == "home" else self.rooms.get(name)
        if not spot:
            return False, "%s has no saved location yet" % self.display(name)
        self.goals.append(name)
        self.goal, self.goal_name, self.polls = spot, name, 0
        self.outcome = self.outcomes.pop(0) if self.outcomes else "reached"
        self.nav = "going home" if name == "home" else "going to " + self.display(name)
        return True, self.nav

    def state(self):
        if self.goal:
            self.polls += 1
            if self.polls > 2 and self.outcome != "never":
                name = self.display(self.goal_name)
                if self.outcome in ("reached", "silent"):
                    self.at = self.goal
                self.nav = {"reached": name + " reached", "stop": name + " cancelled", "silent": self.nav,
                            "failed": name + " failed (no path or robot stuck)"}[self.outcome]
                self.goal = None
        return {"robot": self.at, "goal": self.goal, "nav": self.nav, "nav_ready": self.ready,
                "rooms": self.rooms, "room_labels": self.labels, "home": [0.0, 0.0, 0.0],
                "battery": 12.5, "saved_map": True}


class Base(unittest.TestCase):
    def setUp(self):
        self.robot = FakeRobot()
        self.addCleanup(self.robot.close)
        self.spoken = []
        for p in (mock.patch.object(navigation, "POLL_SECONDS", 0.01),
                  mock.patch.object(config, "ROBOT_URL", self.robot.url),
                  mock.patch.object(speech, "speak", lambda text, stop=None: self.spoken.append(text)),
                  mock.patch.object(config, "LISTEN", False),          # test_voice.py tests the microphone
                  mock.patch("builtins.print")):
            p.start()
            self.addCleanup(p.stop)


class Driving(Base):
    def nav(self, **kw):
        return Navigator(self.robot.url, **kw)

    def fails(self, place, nav=None):
        with self.assertRaises(NavError) as e:
            (nav or self.nav()).go(place)
        return e.exception

    def test_finds_the_room_by_its_name_on_the_robot(self):
        state = self.robot.state()
        self.assertEqual(navigation.find_room("cardiology", state), "room1")
        self.assertEqual(navigation.find_room("internal medicine", state), "room2")
        self.assertEqual(navigation.find_room("reception", state), "home")
        self.assertIsNone(navigation.find_room("orthopedics", state))
        self.assertEqual(navigation.find_room("orthopedics", {"room_labels": {"room5": "Bone clinic"}}), "room5")
        # 25 letters, and the robot's page keeps only 24:
        self.assertEqual(navigation.find_room("obstetrics and gynecology",
                                              {"room_labels": {"room6": "obstetrics and gynecolog"}}), "room6")
        with mock.patch.object(config, "NAV_ROOMS", {"orthopedics": "room2"}):
            self.assertEqual(navigation.find_room("orthopedics", state), "room2")

    def test_every_department_has_a_room_once_the_map_names_are_set(self):
        names = ["Cardiology", "Orthopedics", "Internal Medicine", "Pediatrics"]       # typed on the robot's page
        state = {"room_labels": {f"room{i}": name for i, name in enumerate(names, 1)}}
        self.assertEqual([navigation.find_room(d, state) for d in config.DEPARTMENTS],
                         ["room1", "room2", "room3", "room4"])
        self.assertEqual([p for p in prompts.guide_targets() if navigation.find_room(p, state) is None], [])

    def test_returns_only_after_arriving(self):
        started = []
        self.nav().go("cardiology", on_start=lambda: started.append(True))
        self.assertEqual((self.robot.goals, started, self.robot.goal), (["room1"], [True], None))

    def test_the_robot_never_starts_without_a_usable_room(self):
        self.assertEqual((self.fails("orthopedics").reason, self.fails("orthopedics").moved), ("no_room", False))
        self.assertEqual(self.fails("pediatrics").reason, "no_room")        # named, but no saved location
        self.robot.ready = False
        self.assertEqual(self.fails("cardiology").reason, "not_ready")
        self.assertEqual(self.robot.goals, [])

    def test_stuck_and_stopped_are_told_apart(self):
        self.robot.outcomes = ["failed", "stop"]
        self.assertEqual(self.fails("cardiology").reason, "failed")
        self.assertEqual(self.fails("cardiology").reason, "cancelled")

    def test_too_long_stops_the_robot(self):
        self.robot.outcomes = ["never"]
        self.assertEqual(self.fails("cardiology", self.nav(timeout=0.2)).reason, "timeout")
        self.assertEqual(self.robot.cancels, 1)

    def test_a_short_wifi_drop_does_not_end_the_drive(self):
        def drop():
            self.robot.drop = 2
        self.nav().go("cardiology", on_start=drop)
        self.assertEqual((self.robot.drop, self.robot.goals), (0, ["room1"]))

    def test_losing_the_robot_gives_up(self):
        def drop():
            self.robot.drop = 10 ** 6
        with mock.patch.object(navigation, "LOST_SECONDS", 0.2), self.assertRaises(NavError) as e:
            self.nav().go("cardiology", on_start=drop)
        self.assertEqual(e.exception.reason, "offline")

    def test_no_result_is_decided_by_the_position(self):
        self.robot.outcomes = ["silent"]
        self.nav().go("cardiology")                                       # it stands at the room: arrived

    def test_robot_off(self):
        e = self.fails("cardiology", Navigator("http://127.0.0.1:9"))
        self.assertEqual((e.reason, e.moved), ("offline", False))

    def test_robot_knows_it_is_not_home_after_a_failed_drive(self):
        nav = self.nav()
        bot = Robot(say=lambda t: None, go_to=nav.go)
        with self.assertRaises(NavError):
            bot.take_to("orthopedics")                                      # never left
        bot.go_home()
        self.assertEqual(self.robot.goals, [])
        self.robot.outcomes = ["failed"]
        with self.assertRaises(NavError):
            bot.take_to("cardiology")                                     # stuck on the way
        bot.go_home()
        self.assertEqual(self.robot.goals, ["room1", "home"])


class Words(unittest.TestCase):
    def test_patient_is_told_by_name_without_the_medical_reason(self):
        f = {"name": "Omar", "complaint": "chest tightness"}
        self.assertEqual(prompts.arrival_patient("cardiology", f),
                         "Omar, here we are. This is the Cardiology department, as you asked. "
                         "Please have a seat. You will be informed when your turn comes. "
                         "I hope you get well soon.")
        self.assertEqual(prompts.arrival_patient("internal medicine", {"name": "declined"}),
                         "Here we are. This is the Internal Medicine department, as you asked. "
                         "Please have a seat. You will be informed when your turn comes. "
                         "I hope you get well soon.")
        self.assertTrue(prompts.arrival_patient("pediatrics", {"name": "Lina", "for_other": True})
                        .endswith("Please have a seat. You will be informed when it is Lina's turn. "
                                  "I hope Lina gets well soon."))


class Window(Base):
    """The real window and the real LangGraph, driving the fake robot."""

    def setUp(self):
        super().setUp()
        for p in (mock.patch.object(visits, "READ_SECONDS", 0.05), mock.patch.object(visits, "ARRIVED_SECONDS", 0.05),
                  mock.patch.object(time, "sleep", lambda s: REAL_SLEEP(min(s, 0.05))),
                  mock.patch.object(tk.Tk, "deiconify"), mock.patch.object(tk.Tk, "focus_force")):
            p.start()
            self.addCleanup(p.stop)
        while not mediguide_demo.UI.empty():
            mediguide_demo.UI.get_nowait()

    def pump(self, until, seconds=15):
        """Run the window until something is true."""
        end = time.monotonic() + seconds
        while not until():
            self.assertLess(time.monotonic(), end, "timed out; card: " + self.app.card_title.cget("text"))
            self.app.root.update()
            REAL_SLEEP(0.005)

    def wait(self, seconds):
        end = time.monotonic() + seconds
        self.pump(lambda: time.monotonic() > end)

    def start(self, app_class=None):
        self.app = (app_class or mediguide_demo.App)()
        self.app.root.withdraw()                  # hidden: nobody can type in it by accident
        WINDOWS.append(self.app)
        self.addCleanup(self.close_window)
        self.app.show_idle()
        self.app.root.after(10, self.app.tick)

    def close_window(self):
        root = self.app.root
        for timer in root.tk.splitlist(root.tk.call("after", "info")):
            root.after_cancel(timer)
        root.destroy()

    def type(self, text):
        self.pump(lambda: self.app.active and not self.app.busy)
        self.app.entry.insert(0, text)
        self.app.on_send()

    def check_in(self, name="Omar", dep="cardiology"):
        """One patient: complaint and name in one message, then 'yes'."""
        f = form("chest tightness", "3 days", "2 (medium)", name=name, department=dep)
        p = mock.patch.object(llm, "chat", fake_chat([f], department=dep))
        p.start()
        self.addCleanup(p.stop)
        self.type(f"I'm {name}, my chest feels tight")
        self.type("yes")

    def logs(self):
        return [n for n in os.listdir(records.LOG_DIR) if n.endswith(".txt")]


class WholeVisit(Window):
    def test_patient_is_taken_there_told_by_name_and_the_robot_comes_home(self):
        self.start()
        self.app.person_request()
        self.check_in()
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.robot.goals, ["room1", "home"])
        self.assertEqual(self.spoken, [prompts.GREETING, self.spoken[1], prompts.closing("cardiology", "Omar"),
                                       prompts.arrival_patient("cardiology", {"name": "Omar"})])
        self.assertIn("Please have a seat. You will be informed when your turn comes.", self.spoken[-1])
        self.assertEqual(self.app.card_title.cget("text"), "Hello! :)")

    def test_back_to_idle_ends_the_talk_and_waits_for_the_next_patient(self):
        self.start()
        self.app.person_request()
        with mock.patch.object(llm, "chat", fake_chat([form("cough", reply="May I have your name, please?")])):
            self.type("I have a cough")
            self.pump(lambda: not self.app.busy)
        self.assertTrue(self.app.end_visit())
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.app.card_title.cget("text"), "Hello! :)")
        self.assertEqual(self.robot.goals, [])
        self.app.person_request()                                          # the next patient can start
        self.assertTrue(self.app.active)

    def test_back_to_idle_while_the_agent_thinks_ignores_its_late_answer(self):
        self.start()
        self.app.person_request()
        release = threading.Event()

        def slow_turn(text, session):
            release.wait(5)
            return "Great, please follow me.", form("chest pain", name="Omar", department="cardiology"), True, "cardiology"
        with mock.patch.object(visits.intake, "next_turn", slow_turn):
            self.type("my chest hurts")
            self.assertTrue(self.app.busy)
            self.assertTrue(self.app.end_visit())
            self.pump(lambda: not self.app.active)
            release.set()
            self.wait(0.5)
        self.assertFalse(self.app.active)
        self.assertEqual(self.robot.goals, [])                             # it never drove off
        self.assertNotIn("Great, please follow me.", self.spoken)

    def test_back_to_idle_is_refused_once_the_check_in_is_done(self):
        self.start()
        self.app.person_request()
        self.check_in()
        self.pump(lambda: self.app.guiding)
        self.assertFalse(self.app.end_visit())
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.robot.goals, ["room1", "home"])              # the visit went on as usual

    def test_unknown_room_asks_staff_and_the_robot_stays(self):
        self.start()
        self.app.person_request()
        self.check_in(dep="orthopedics")
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.robot.goals, [])
        self.assertIn("a staff member will help you", self.spoken[-1])

    def test_stuck_on_the_way_never_says_here_we_are_and_still_goes_home(self):
        self.robot.outcomes = ["failed"]
        self.start()
        self.app.person_request()
        self.check_in()
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.robot.goals, ["room1", "home"])
        self.assertFalse(any("here we are" in s for s in self.spoken))

    def test_after_stop_it_waits_for_a_person_before_moving_again(self):
        self.robot.outcomes = ["stop"]
        self.start()
        self.app.person_request()
        self.check_in()
        self.pump(lambda: self.app.home_button.winfo_manager())
        self.wait(0.5)
        self.assertEqual(self.robot.goals, ["room1"])                     # has not moved by itself
        self.app.home_button.invoke()
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.robot.goals, ["room1", "home"])

    def test_cannot_get_home_asks_for_help_instead_of_going_idle(self):
        self.robot.outcomes = ["reached", "failed", "failed"]
        self.start()
        self.app.person_request()
        self.check_in()
        self.pump(lambda: self.app.home_button.winfo_manager())
        self.assertTrue(self.app.active)                                  # no new patient yet
        self.app.home_button.invoke()
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.robot.goals, ["room1", "home", "home", "home"])

    def nurse_takes_it(self, nurse):
        """What the nurses' station does when a nurse presses "I'm coming" on the newest alert."""
        def press():
            end = time.monotonic() + 10
            while time.monotonic() < end:
                alerts = [a for a in records.emergencies() if a.get("session") == self.app.visit_session]
                if alerts:
                    records.acknowledge(alerts[0]["id"], by=nurse)
                    return
                REAL_SLEEP(0.02)
        threading.Thread(target=press, daemon=True).start()

    def test_emergency_never_drives_and_says_which_nurse_is_coming(self):
        self.start()
        self.app.person_request()
        self.app.visit_session = self.app.visit.session
        self.nurse_takes_it("Mona")
        self.type("my husband is not breathing")
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.robot.goals, [])
        self.assertIn(prompts.EMERGENCY_REPLY, self.spoken)
        self.assertIn("Nurse Mona is coming to help you now. Please stay right here.", self.spoken)

    def test_when_no_nurse_answers_the_robot_still_reassures_and_frees_itself(self):
        self.start()
        with mock.patch.object(config, "EMERGENCY_WAIT_SECONDS", 0.5):
            self.app.person_request()
            self.type("my husband is not breathing")
            self.pump(lambda: not self.app.active)
        self.assertEqual(self.spoken[-1], prompts.NURSE_LATE)

    def test_directions_only_goes_there_and_back(self):
        self.robot.rooms["room3"] = [1.0, 1.0, 0.0]
        self.start()
        self.app.person_request()
        with mock.patch.object(llm, "chat", fake_chat([form(guide_to="pediatrics", place_asked="pediatrics")])):
            self.type("where is pediatrics?")
            self.pump(lambda: not self.app.active)
        self.assertEqual(self.robot.goals, ["room3", "home"])
        self.assertEqual(self.spoken[-1], "Here we are, this is the Pediatrics department.")

    def test_someone_who_walks_away_without_a_word_does_not_block_the_robot(self):
        self.start()
        self.app.person_request()
        self.assertEqual(config.NO_ANSWER_SECONDS, 30)
        self.app.last_typed -= 29
        self.wait(0.3)
        self.assertTrue(self.app.active)                                  # 29 s: still waiting
        self.app.last_typed -= 1
        self.pump(lambda: not self.app.active, seconds=3)                 # 30 s: next person, please

    def test_slow_typing_is_not_silence_and_is_not_shown_to_the_next_person(self):
        self.start()
        self.app.person_request()
        self.app.last_typed -= 29
        self.app.entry.insert(0, "my che")                                # typing starts the 30 s again
        self.app.last_typed -= 25
        self.wait(0.3)
        self.assertTrue(self.app.active)
        self.app.last_typed -= 5
        self.pump(lambda: not self.app.active, seconds=3)                 # typed a little, then left
        self.app.person_request()
        self.assertEqual(self.app.entry.get(), "")

    def test_a_patient_who_already_answered_keeps_the_longer_limit(self):
        self.start()
        self.app.person_request()
        with mock.patch.object(llm, "chat", fake_chat([form("cough", reply="May I have your name, please?")])):
            self.type("I have a cough")
            self.pump(lambda: not self.app.busy)
        self.app.last_typed -= 60
        self.wait(0.3)
        self.assertTrue(self.app.active)

    def test_camera_opens_again_for_the_next_patient(self):
        """Stage 1 to 5 and back to 1, twice. Only the camera itself is faked."""
        opened = []

        def run(source, on_request, preview, stop_after_request):
            opened.append(list(self.robot.goals))                         # where the robot had been by then
            if len(opened) <= 2:
                on_request()
            else:
                threading.Event().wait()                                  # keeps watching

        with mock.patch.dict(sys.modules, {"home_test": types.SimpleNamespace(run=run)}):
            sys.modules.pop("mediguide_camera", None)
            import mediguide_camera
        self.start(mediguide_camera.CameraApp)
        threading.Thread(target=mediguide_camera.camera_cycle, args=(self.app, 0, False), daemon=True).start()
        self.check_in("Omar")
        self.pump(lambda: len(opened) == 2)
        self.check_in("Mona")
        self.pump(lambda: len(opened) == 3)
        self.assertEqual(opened, [[], ["room1", "home"], ["room1", "home"] * 2])
        self.assertEqual([s.split(",")[0] for s in self.spoken if "here we are" in s], ["Omar", "Mona"])


if __name__ == "__main__":
    unittest.main()
