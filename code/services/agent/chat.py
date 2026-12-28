"""Talk to the robot from the keyboard, one patient after another.

    /left   the person walked away (what the perception package reports): reset, greet the next one
    /quit   stop (Ctrl+C works too)

A check-in also resets after SESSION_TIMEOUT_SECONDS of silence. Logs, check-in summaries
and emergency alerts are deleted after LOG_RETENTION_HOURS. Staff see alerts on the
dashboard: python services/dashboard/server.py
"""
import os
import queue
import re
import threading
from datetime import datetime

import debuglog
import intake
import prompts
import records
from llm import config
from robot import Robot

LOG_DIR = records.LOG_DIR                   # same place wherever you run from
os.makedirs(LOG_DIR, exist_ok=True)


def slugify(text, max_words=5):
    words = re.sub(r"[^a-zA-Z0-9\s]", "", text).lower().split()[:max_words]
    return "-".join(words) or "empty"


_lines = queue.Queue()


def _read_keyboard():
    while True:
        try:
            _lines.put(input())
        except (EOFError, KeyboardInterrupt):
            _lines.put(None)
            return


def wait_for_patient(session):
    """The next line typed, or 'timeout' if the patient has been silent too long."""
    while True:
        try:
            return _lines.get(timeout=1)
        except queue.Empty:
            if intake.is_idle(session):
                return "/timeout"


class Visit:
    """One patient: their chat log, from the greeting until they are guided or leave."""

    def __init__(self):
        self.session = intake.new_session()
        debuglog.new_visit(self.session)
        self.stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        self.tmp_path = os.path.join(LOG_DIR, f"{self.stamp}_{self.session[:6]}_running.txt")
        self.first_message, self.department, self.form = "", "incomplete", {}

    def log(self, line):
        with open(self.tmp_path, "a", encoding="utf-8") as f:
            f.write(line + "\n")

    def close(self):
        if self.form.get("guide_only") or not self.first_message:
            if os.path.exists(self.tmp_path):
                os.remove(self.tmp_path)     # only directions, or nobody spoke: keep no log
            if self.form.get("guide_only"):
                print("Directions only: no log saved.")
        elif os.path.exists(self.tmp_path):
            topic = self.form.get("complaint") or self.first_message   # name the log after the complaint
            final_name = f"{self.stamp}_{self.department}_{slugify(topic)}.txt"
            if os.path.exists(os.path.join(LOG_DIR, final_name)):     # two visits in the same second
                final_name = final_name[:-4] + f"_{self.session[:6]}.txt"
            os.replace(self.tmp_path, os.path.join(LOG_DIR, final_name))
            print("Log saved:", final_name)


def finish_visit(visit, robot, dep):
    """After the last reply: guide, say goodbye to the patient at the destination, go home."""
    form = visit.form
    if form.get("guide_only"):
        if dep in prompts.guide_targets() and dep != robot.home:
            robot.guide(dep)                 # "Here we are, this is the Pediatrics department."
        return
    if dep in config.DEPARTMENTS:
        summary = prompts.arrival_summary(dep, form, datetime.now().strftime("%H:%M"))
        visit.log("Summary: " + summary)
        records.add_checkin(visit.session, dep, summary, form)
        robot.guide(dep, prompts.arrival_patient(dep, form))
    # emergency / staff / left / reception: the robot stays with the person, nothing to guide


def run():
    removed = records.purge_old()
    if removed:
        print(f"(deleted {removed} records older than {config.LOG_RETENTION_HOURS} h)")
    threading.Thread(target=_read_keyboard, daemon=True).start()
    robot = Robot()
    print("Commands: /left = the person walked away, /quit = stop.\n")
    while True:
        visit = Visit()
        hello = intake.greeting()            # the robot speaks first
        print("Robot:", hello)
        visit.log("Robot: " + hello)
        print("Patient: ", end="", flush=True)
        quit_all = False
        try:
            while True:
                text = wait_for_patient(visit.session)
                if text is None or text.strip() == "/quit":
                    quit_all = True
                    break
                text = text.strip()
                if text in ("/left", "/timeout"):
                    why = "the person left" if text == "/left" else "no answer for a while"
                    print(f"\n[session reset: {why}]\n")
                    visit.log(f"Reset: {why}")
                    intake.on_person_left(visit.session)
                    break
                if not text:
                    print("Patient: ", end="", flush=True)
                    continue
                visit.first_message = visit.first_message or text
                visit.log("Patient: " + text)
                try:
                    reply, form, done, dep = intake.next_turn(text, visit.session)
                except RuntimeError as e:    # no key / every model failed: say why, no traceback
                    print("Error:", e)
                    visit.log("Error: " + str(e))
                    quit_all = True
                    break
                visit.form = form or {}
                print("Robot:", reply)
                print("       form:", {k: v for k, v in visit.form.items() if k != "reply"})
                visit.log("Robot: " + reply)
                visit.log("  form: " + str(visit.form))
                if done:
                    visit.department = dep.lower().replace(" ", "-")
                    print("Department:", dep)
                    visit.log("Department: " + str(dep))
                    finish_visit(visit, robot, dep)
                    intake.end_session(visit.session)
                    print()
                    break
                print("Patient: ", end="", flush=True)
        except KeyboardInterrupt:
            quit_all = True
        finally:
            visit.close()
        if quit_all:
            break


if __name__ == "__main__":
    run()
