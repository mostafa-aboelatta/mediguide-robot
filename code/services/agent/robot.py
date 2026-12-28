"""The robot's body, as the chat sees it: speak, drive to a place, come back home.

mediguide_demo.py passes the real ones: speech.py and navigation.py. The two below only
print, so chat.py can be tried on a PC.
"""
from llm import config
import prompts


def _say(text):
    print("Robot (speaking):", text, flush=True)


def _go_to(place):
    print(f"[nav] driving to {place}...", flush=True)


def _prepare(text):
    pass


class Robot:
    def __init__(self, say=_say, go_to=_go_to, home=config.HOME, prepare=_prepare):
        self.say, self.go_to, self.home, self.prepare = say, go_to, home, prepare
        self.at = home

    def _drive(self, place):
        if place == self.at:
            return
        before, self.at = self.at, None      # somewhere on the way until it arrives
        try:
            self.go_to(place)
        except Exception as e:
            if getattr(e, "moved", True) is False:
                self.at = before             # it never started, so it is still there
            raise
        self.at = place

    def take_to(self, target, words=None):
        """Walk the patient to target and say the words there (or just 'Here we are')."""
        words = words or prompts.arrival_line(target)
        if target != self.at:
            self.prepare(words)              # the voice makes the sound while it drives: no wait on arrival
        self._drive(target)
        self.say(words)

    def guide(self, target, words=None):
        """take_to(), then back home to reception for the next person."""
        self.take_to(target, words)
        self.go_home()

    def go_home(self):
        self._drive(self.home)
