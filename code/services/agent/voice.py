"""One spoken question, then one spoken answer, beside the typed chat.

ask("How long has it hurt?") says the question, then listens until the patient answers.
stop() ends both at once: the patient started to type, or the visit is over.
It only talks to the window through on_state(name) and on_heard(text, stop), called from its own thread.

States:  off        not listening (typing, or the robot is thinking)
         speaking   the robot is talking
         listening  waiting for the patient to speak
         missed     listening again, the last sound had no words in it
         hearing    the patient is speaking
         reading    turning the speech into text
         broken     no microphone, or the internet failed twice: typing only
"""
import sys
import threading

import debuglog
import listen
import speech
from llm import config


class Voice:
    def __init__(self, on_state, on_heard):
        self.on_state, self.on_heard = on_state, on_heard
        self.state = "off"
        self._stop = threading.Event()

    def ask(self, question=None):
        """Say the question (if any), then listen for the answer. Returns at once."""
        self._stop.set()
        self._stop = threading.Event()
        threading.Thread(target=self._run, args=(question, self._stop), daemon=True).start()

    def stop(self):
        self._stop.set()
        self._set("off", self._stop, force=True)

    @property
    def patient_is_speaking(self):
        return self.state in ("hearing", "reading")

    def _set(self, state, stop, force=False):
        if stop is self._stop and (force or not stop.is_set()):     # an older question may not change it any more
            self.state = state
            self.on_state(state)

    def _run(self, question, stop):
        if question:
            self._set("speaking", stop)
            speech.speak(question, stop)
        state, failed = "listening", 0
        try:
            while not stop.is_set():
                if not config.LISTEN:
                    self._set("off", stop)
                    return
                self._set(state, stop)
                sound = listen.record(stop, on_speech=lambda: self._set("hearing", stop),
                                      on_dropped=lambda: self._set(state, stop))   # a cough: speak now again
                if sound is None:
                    return
                debuglog.patient_done()      # the time until the robot answers starts here
                self._set("reading", stop)
                try:
                    text = listen.to_text(sound)
                except listen.NoInternet:    # often only a moment: ask the patient to say it again, once
                    failed += 1
                    if failed == 2:
                        self._set("broken", stop)
                        return
                    text = ""
                if text and not stop.is_set():
                    self.on_heard(text, stop)
                    return
                state = "missed"
        except Exception as e:               # no microphone, or it was unplugged
            print(f"[voice] the microphone cannot be used: {type(e).__name__}: {e}", file=sys.stderr)
            self._set("broken", stop)
