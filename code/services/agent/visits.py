"""One visit, stage by stage, without any screen.

Two screens show it: the laptop window (mediguide_demo.py) and, on the robot, a web page
(mediguide_robot.py). A screen class adds the show_... methods at the end of Visits.

  1. idle      waiting for a person (the camera, F2 or a button)     person_request()
  2. chat      the robot asks out loud; the patient speaks or      voice.py, send(),
               types; LangGraph answers; the log is saved          ask_agent(), finish()
  3. drive     the department is read from the log, the robot goes guide() -> navigation.py
  4. arrival   it tells the patient where they are, by name        _say() -> speech.py
  5. home      it drives back, then stage 1 again                  come_home()
With ROBOT_URL set in .env the robot really drives; without it stages 3 and 5 are simulated.

Threads: everything that changes the screen goes through UI (a queue); the screen's own loop
runs it with tick_once(). Talking to the AI, speaking and driving happen in worker threads.
"""
import glob
import os
import queue
import threading
import time
from datetime import datetime

import debuglog
import intake
import navigation
import prompts
import records
import speech
from llm import config
from robot import Robot
from chat import Visit
from voice import Voice

READ_SECONDS = 10           # how long a message for the patient stays on the screen
ARRIVED_SECONDS = 0         # at the department: after the robot has spoken, this long before it drives home
                            # (0 since 2026-12-20: it drives home as soon as the arrival line is spoken)
HOME_TRIES = 2              # tries to drive home before asking staff for help

# What the chat shows under the conversation, for each state of voice.py.
VOICE_LINE = {"off": "Type your answer, or press Speak.",
              "speaking": "\U0001F50A  Speaking...",
              "listening": "\U0001F3A4  Listening: speak now, or type below.",
              "missed": "\U0001F3A4  Sorry, I didn't catch that. Say it again, or type below.",
              "hearing": "\U0001F3A4  I hear you...",
              "reading": "One moment...",
              "broken": "I can't hear you right now. Please type your answer."}

UI = queue.Queue()          # worker threads put small functions here; the screen's loop runs them


def ui(fn, *args):
    UI.put(lambda: fn(*args))


def saved_log(visit):
    """Path of the visit's saved log, or None if it was not saved."""
    files = [f for f in glob.glob(os.path.join(records.LOG_DIR, visit.stamp + "_*.txt"))
             if not f.endswith("_running.txt")]
    return max(files, key=os.path.getmtime) if files else None


class Visits:
    def __init__(self):
        self.visit = None
        self.active = False     # a visit is running
        self.busy = False       # waiting for the agent, or the robot is guiding
        self.guiding = False    # check-in over: closing words, drive, emergency wait (no "Back to idle" then)
        self.leave_lock = threading.Lock()   # "Back to idle" and the agent's answer never cross
        self.place = None
        self.last_typed = 0.0   # when the visit opened, or the text in the box last changed
        self.nav = navigation.make_navigator()
        self.robot = Robot(say=self._say, go_to=self._go_to, prepare=speech.prepare)
        self.go_home_pressed = threading.Event()
        self.voice = Voice(on_state=lambda state: ui(self.show_voice, state),
                           on_heard=lambda text, stop: ui(self.heard, text, stop))

    def show_idle(self):
        self.voice.stop()
        self.active, self.busy, self.visit, self.place, self.guiding = False, False, None, None, False
        self.show_idle_screen()

    def end_visit(self):
        """The "Back to idle" button: end the conversation now and wait for the next patient.
        Refused once the check-in is over (the robot is about to guide, is driving, or waits for a
        nurse): the STOP button and the drive home handle those. Returns True if it ended a visit."""
        with self.leave_lock:
            if not self.active or self.guiding:
                return False
            self.reset("Back to idle pressed on the robot page")
            return True

    def for_visit(self, v, fn, *args):
        """Queue fn for the screen, but only if visit v is still the current one when it runs:
        an answer that comes back after "Back to idle" must not talk to the next patient."""
        UI.put(lambda: fn(*args) if self.visit is v else None)

    # ---- a visit ----
    def person_request(self):
        """Someone is standing in front of the robot (the camera, F2 or a button)."""
        if self.active:
            return
        self.active = True
        self.last_typed = time.time()
        self.visit = Visit()
        hello = intake.greeting()
        self.visit.log("Robot: " + hello)
        self.show_chat()
        self.add("MediGuide", hello)
        self.ready_for_answer()
        self.voice.ask(hello)

    def request_from_thread(self):
        UI.put(self.person_request)

    def typing(self, has_text):
        """The text in the typing box changed (keys, paste or an on-screen keyboard)."""
        self.last_typed = time.time()
        if has_text and self.voice.state not in ("off", "broken"):
            self.voice.stop()              # this answer is typed: stop talking and listening

    def answer(self, text):
        """A typed answer. Returns False if it can't be taken now (empty, or the robot is busy)."""
        text = text.strip()
        if not text or self.busy or not self.active:
            return False
        self.send(text)
        return True

    def on_mic(self):
        """The Speak / Stop button."""
        if self.busy or not self.active:
            return
        if self.voice.state in ("off", "broken", "speaking"):
            self.voice.ask()               # listen now, without waiting for the end of the sentence
        else:
            self.voice.stop()

    def heard(self, text, stop):
        """A spoken answer. `stop` is set if the patient typed, or left, in the meantime."""
        if not stop.is_set() and self.active and not self.busy:
            self.send(text)

    def show_voice(self, state):
        if state == "listening":
            self.last_typed = time.time()  # the time to answer starts when the question is over
        if state == "off" and self.busy:
            line = "One moment..."
        elif state == "off" and not config.LISTEN:
            line = "Type your answer."
        else:
            line = VOICE_LINE[state]
        self.show_voice_line(line, state)

    def send(self, text):
        """The patient's answer, typed or spoken: the same from here on."""
        self.busy = True
        debuglog.patient_done(keep=True)   # typed: the wait starts now (spoken: it started when the speech ended)
        self.voice.stop()
        v = self.visit
        v.first_message = v.first_message or text
        v.log("Patient: " + text)
        self.add("Patient", text)
        threading.Thread(target=self.ask_agent, args=(v, text), daemon=True).start()

    def ask_agent(self, v, text):
        try:
            reply, form, done, dep = intake.next_turn(text, v.session)
        except Exception as e:
            print("[visit] agent error:", e)
            self.for_visit(v, self.add, "System", "Error: " + str(e))
            self.for_visit(v, self.next_answer)
            return
        with self.leave_lock:
            if self.visit is not v:            # "Back to idle" was pressed while the agent thought
                return
            self.guiding = bool(done)          # from here on the visit can't be ended from the page
        v.form = form or {}
        v.log("Robot: " + reply)
        v.log("  form: " + str(v.form))
        self.for_visit(v, self.add, "MediGuide", reply)
        if not done:
            self.for_visit(v, self.next_answer, reply)
            return
        v.department = dep.lower().replace(" ", "-")
        v.log("Department: " + str(dep))
        self.finish(v, dep, reply)

    def next_answer(self, question=None):
        self.busy = False
        self.voice.ask(question)

    def finish(self, v, dep, reply):
        try:
            if dep == "emergency":                 # the staff were alerted before the reply came back
                ui(self.show_card, "STAFF ARE COMING", "Please stay where you are.", "#b71c1c")
            spoken = speech.speak(reply)
            if dep == "emergency":
                self.wait_for_nurse(v)
            elif dep == "staff":
                time.sleep(2)
                ui(self.show_card, "A staff member is coming", "Please wait here.", "#e65100")
                time.sleep(10)
            elif dep == "left":
                pass
            elif dep in config.DEPARTMENTS and not v.form.get("guide_only"):
                # Check-in done: the patient said yes and is waiting to be guided.
                if not spoken:
                    time.sleep(3)                  # time to read the closing message
                summary = prompts.arrival_summary(dep, v.form, datetime.now().strftime("%H:%M"))
                v.log("Summary: " + summary)
                records.add_checkin(v.session, dep, summary, v.form)
                v.close()                          # save the log
                log_path = saved_log(v)
                target = navigation.department_from_log(log_path) if log_path else None
                if target in config.DEPARTMENTS:
                    self.guide(target, prompts.arrival_patient(target, v.form))
                else:
                    print("[nav] no destination in the saved log: not driving")
                    self.show_staff_card()
            else:
                time.sleep(3)
                if v.form.get("guide_only") and dep in prompts.guide_targets() and dep != config.HOME:
                    self.guide(dep)                # directions only: "Here we are, this is the ..."
                if dep == "reception":
                    ui(self.show_card, "Reception", "Please ask at the reception desk.", "#37474f")
                    time.sleep(6)
        except Exception as e:
            print("[visit] error while guiding:", e)
        finally:
            intake.end_session(v.session)
            v.close()                              # does nothing if already saved
            ui(self.show_idle)

    def wait_for_nurse(self, v):
        """After an emergency: wait at most EMERGENCY_WAIT_SECONDS for a nurse to accept the alert on
        the nurses' station. Accepted: say which nurse is coming. Not accepted in time: tell the
        patient the request was sent (the nurses' station keeps alarming until someone accepts).
        Either way the robot is then free for the next patient."""
        end = time.time() + config.EMERGENCY_WAIT_SECONDS
        taken = None
        while time.time() < end and self.visit is v:
            try:
                taken = records.acknowledgement(v.session)
            except Exception as e:                 # a half-written file: ask again
                print("[visit] could not read the acknowledgements:", e)
            if taken:
                break
            time.sleep(1)
        if self.visit is not v:
            return
        if taken:
            nurse = prompts.nurse_title(taken.get("by"))
            v.log(f"Acknowledged by {taken.get('by')} at {taken.get('time')}")
            text = prompts.NURSE_COMING.format(nurse=nurse)
            ui(self.add, "MediGuide", text)
            ui(self.show_card, nurse.upper() + " IS COMING", "Please stay where you are.", "#b71c1c")
        else:
            v.log("No nurse accepted the alert in time")
            text = prompts.NURSE_LATE
            ui(self.add, "MediGuide", text)
            ui(self.show_card, "EMERGENCY REQUEST SENT", "A nurse will come to you. Please stay here.", "#b71c1c")
        if not speech.speak(text):
            time.sleep(READ_SECONDS)               # no voice: time to read the card

    def guide(self, place, words=None):
        """Stages 3 to 5: take the patient there, say the words, come back home.
        Returns only when the robot is home, so the next visit always starts from there."""
        stopped = False
        try:
            self.robot.take_to(place, words)
        except navigation.NavError as e:
            print(f"[nav] did not reach {place}: {e.reason}: {e}", flush=True)
            stopped = e.reason == "cancelled"
            self.show_staff_card()
        self.come_home(stopped)

    def show_staff_card(self):
        text = "I'm sorry, I can't take you there myself. Please wait here, a staff member will help you."
        ui(self.show_card, "A staff member will help you", text, "#e65100")
        speech.speak(text)
        time.sleep(READ_SECONDS)

    def come_home(self, stopped=False):
        """stopped: someone pressed STOP, so the robot must not start again by itself."""
        while True:
            for _ in range(0 if stopped else HOME_TRIES):
                try:
                    self.robot.go_home()
                    return
                except navigation.NavError as e:
                    print(f"[nav] did not get home: {e.reason}: {e}", flush=True)
                    if e.reason == "cancelled":
                        break
                    time.sleep(5)
            self.go_home_pressed.clear()
            ui(self.show_home_help)
            self.go_home_pressed.wait()
            stopped = False

    def quit(self):
        self.voice.stop()
        if self.nav.driving:
            self.nav.cancel()              # never leave the robot driving with nobody watching
        self.close()

    def reset(self, why):
        v = self.visit
        if v:
            v.log("Reset: " + why)
            intake.on_person_left(v.session)
            v.close()
        print(f"[session reset: {why}]")
        self.show_idle()

    # ---- the robot's body: navigation.py drives, speech.py talks ----
    def spoken(self, place):
        return config.DEPARTMENT_SPOKEN.get(place, place.title())

    def _go_to(self, place):
        """Returns when the robot has arrived; raises NavError if it doesn't get there."""
        if place == config.HOME:
            card = ("Going back to reception...", "", "#37474f")
        else:
            self.place = place
            card = ("Follow me", self.spoken(place), "#1b5e20")
        self.nav.go(place, on_start=lambda: ui(self.show_card, *card))

    def _say(self, text):
        print("Robot (speaking):", text, flush=True)
        ui(self.show_card, self.spoken(self.place or config.HOME), text, "#0d47a1")
        speech.speak(text)
        time.sleep(ARRIVED_SECONDS)                # the patient reads it too, then the robot drives home

    # ---- the screen's loop ----
    def tick_once(self):
        """Run what the worker threads asked for; end a visit nobody answers any more."""
        while True:
            try:
                fn = UI.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception as e:
                print("[ui] error:", e)
        v = self.visit
        # is_idle() only counts from the first answer; someone may also leave without saying anything.
        said_nothing = v and not v.first_message and time.time() - self.last_typed > config.NO_ANSWER_SECONDS
        talking = self.voice.state == "speaking" or self.voice.patient_is_speaking
        if self.active and not self.busy and not talking and v and (said_nothing or intake.is_idle(v.session)):
            self.reset("no answer for a while")

    def start(self):
        if not any(p["key"] for p in config.PROVIDERS.values()):
            print("No API key found: put GROQ_API_KEY or GEMINI_API_KEY in the .env file.")
        navigation.report()
        self.show_idle()

    # ---- what a screen shows: a screen class fills these in ----
    def show_idle_screen(self):
        raise NotImplementedError

    def show_card(self, title, body="", color="black"):
        raise NotImplementedError

    def show_home_help(self):
        """The robot can't get back to reception: ask staff to clear the way, then go_home_pressed.set()."""
        raise NotImplementedError

    def show_chat(self):
        """An empty conversation for a new patient."""
        raise NotImplementedError

    def add(self, who, text):
        """who: MediGuide, Patient or System."""
        raise NotImplementedError

    def show_voice_line(self, line, state):
        raise NotImplementedError

    def ready_for_answer(self):
        """The conversation has started (e.g. put the cursor in the typing box)."""

    def close(self):
        """The program ends."""
