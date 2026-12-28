"""Tests for speaking and listening. No microphone, speaker, key or internet is used.

Run from this folder:  python -m unittest test_voice
"""
import os
os.environ["DEBUG_LOG"] = "0"     # tests never write the real debug log
os.environ["USAGE_LIMITS"] = "0"   # fake requests come hundreds a second: no free-tier counting
import queue
import sys
import threading
import time
import types
import unittest
from unittest import mock

import numpy as np

import listen
import llm
import prompts
import speech
import test_navigation
from llm import config
from test_intake import fake_chat, form

REAL_SLEEP = time.sleep


def vowel(seconds, volume=3000):
    """Something the speech detector takes for a voice: a 130 Hz buzz shaped like "ah"."""
    t = np.arange(int(seconds * listen.RATE)) / listen.RATE
    tone = sum(np.exp(-((f - 700) / 300) ** 2) * np.sin(2 * np.pi * f * t) + 0.6 * np.exp(-((f - 1200) / 250) ** 2)
               * np.sin(2 * np.pi * f * t) for f in range(130, 3500, 130))
    return tone / np.abs(tone).max() * volume


def room(seconds, volume=40):
    return np.random.default_rng(1).normal(0, volume, int(seconds * listen.RATE))


def frames(*sounds):
    data = np.concatenate(sounds).astype("int16").tobytes()
    size = listen.FRAME * 2
    return [data[i:i + size] for i in range(0, len(data) - size + 1, size)]


def seconds(sound):
    return len(sound) / 2 / listen.RATE


class Recording(unittest.TestCase):
    def record(self, *sounds):
        self.noticed = 0

        def noticed():
            self.noticed += 1
        return listen.record(threading.Event(), on_speech=noticed, frames=frames(*sounds))

    def test_records_one_answer_with_its_beginning_and_stops_when_quiet(self):
        sound = self.record(room(2), vowel(1.5), room(3))
        self.assertEqual(self.noticed, 1)
        self.assertGreater(seconds(sound), 1.5 + 0.9)           # nothing cut off
        self.assertLess(seconds(sound), 1.5 + 1.6)              # did not wait for all 3 quiet seconds

    def test_a_short_yes_is_enough(self):
        self.assertIsNotNone(self.record(room(1), vowel(0.35), room(2)))

    def test_a_pause_to_think_does_not_end_the_answer(self):
        sound = self.record(room(1), vowel(1), room(0.7), vowel(1), room(2))
        self.assertGreater(seconds(sound), 2.7)

    def test_an_empty_or_noisy_room_records_nothing(self):
        self.assertIsNone(self.record(room(5)))
        self.assertIsNone(self.record(room(5, volume=1500)))
        self.assertIsNone(self.record(room(2), room(0.04, volume=9000), room(2)))     # a bang
        self.assertEqual(self.noticed, 0)

    def test_a_voice_far_away_is_ignored(self):
        self.assertIsNone(self.record(room(1, volume=2), vowel(2, volume=100), room(1, volume=2)))
        self.assertIsNotNone(self.record(room(1, volume=2), vowel(2, volume=1000), room(2, volume=2)))

    def test_a_microphone_that_adds_a_constant_like_the_robots_camera(self):
        offset = 274                                      # measured on the Logitech C270
        self.assertLess(listen.loudness(frames(room(1, volume=2) + offset)[0]), 5)
        self.assertIsNone(self.record(room(1, volume=2) + offset, vowel(2, volume=100) + offset, room(1, volume=2) + offset))
        self.assertIsNotNone(self.record(room(1, volume=2) + offset, vowel(2, volume=1000) + offset, room(2, volume=2) + offset))

    def test_an_answer_is_never_longer_than_15_seconds(self):
        self.assertLessEqual(seconds(self.record(room(1), vowel(30))), 15.1)

    def test_people_talking_in_the_background_do_not_hold_the_microphone_open(self):
        # 2026-12-17: 18.4 s recorded for 6 words. Background voices are quieter than the patient.
        sound = self.record(vowel(2, volume=500), vowel(1.5), vowel(8, volume=500))
        self.assertEqual(self.noticed, 1)
        self.assertLess(seconds(sound), 1.5 + 1.6)              # ends soon after the patient stops

    def test_background_voices_alone_do_not_start_a_recording(self):
        self.assertIsNone(self.record(vowel(6, volume=500)))

    def test_a_cough_is_dropped_and_the_answer_after_it_is_kept(self):
        dropped = []
        sound = listen.record(threading.Event(), frames=frames(room(1), vowel(0.15), room(1.5), vowel(1.2), room(2)),
                              on_dropped=lambda: dropped.append(1))
        self.assertEqual(len(dropped), 1)                      # the cough: not sent to the hearing service
        self.assertGreater(seconds(sound), 1.2)                # the real answer
        self.assertLess(seconds(sound), 1.2 + 1.6)             # without the cough in front of it

    def test_only_a_cough_records_nothing(self):
        self.assertIsNone(self.record(room(1), vowel(0.15), room(2)))

    def test_stop_ends_it(self):
        stop = threading.Event()

        def endless():
            for frame in frames(room(1), vowel(1)):
                yield frame
            stop.set()
            yield frame
        self.assertIsNone(listen.record(stop, frames=endless()))


class ToText(unittest.TestCase):
    def setUp(self):
        p = mock.patch("sys.stderr")
        p.start()
        self.addCleanup(p.stop)

    def services(self, gemini, google):
        def service(name, result):
            def fn(sound):
                if isinstance(result, Exception):
                    raise result
                return result
            fn.__name__ = name
            return fn
        for name, result in (("_gemini", gemini), ("_google", google)):
            p = mock.patch.object(listen, name, service(name, result))
            p.start()
            self.addCleanup(p.stop)

    def test_gemini_first(self):
        self.services(" my knee\nhurts ", "wrong")
        self.assertEqual(listen.to_text(b""), "my knee hurts")

    def test_google_takes_over(self):
        self.services(RuntimeError("429"), "my knee hurts")
        self.assertEqual(listen.to_text(b""), "my knee hurts")

    def test_no_words_is_not_an_error(self):
        self.services("", "should not be asked")
        self.assertEqual(listen.to_text(b""), "")

    def test_both_down(self):
        self.services(RuntimeError("429"), OSError("no internet"))
        with self.assertRaises(listen.NoInternet):
            listen.to_text(b"")

    def test_what_is_sent_to_gemini(self):
        sent = {}

        def post(url, headers, json, timeout):
            sent.update(url=url, headers=headers, audio=json["contents"][0]["parts"][0]["inlineData"],
                        hints=json["generationConfig"]["audioTranscriptionConfig"])
            return types.SimpleNamespace(raise_for_status=lambda: None, json=lambda: {
                "candidates": [{"content": {"parts": [{"text": "Yes."}]}}]})
        with mock.patch("requests.post", post), mock.patch.object(config, "GEMINI_KEY", "secret"):
            self.assertEqual(listen.to_text(b"\0\0" * 1600), "Yes.")
        self.assertNotIn("secret", sent["url"])                 # the key must never be in an address
        self.assertEqual(sent["audio"]["mimeType"], "audio/ogg")
        self.assertEqual(sent["hints"]["languageCodes"], ["en-US"])
        self.assertIn("okay", sent["hints"]["customVocabulary"])

    def test_the_longest_answer_is_small_enough_for_a_slow_hotspot(self):
        import io
        import soundfile
        sound = np.concatenate([vowel(10), room(10)]).astype("int16").tobytes()
        for kinds in (("OPUS", "VORBIS"), ("VORBIS",)):         # ("VORBIS",): like on the robot
            small = listen._ogg(sound, kinds)
            self.assertLess(len(small), len(sound) / 5)
            self.assertAlmostEqual(soundfile.info(io.BytesIO(small)).duration, 20, delta=0.2)

    def test_english_only_background_arabic_is_not_an_answer(self):
        self.services("يا جماعة فين الدكتور ok", "should not be asked")
        self.assertEqual(listen.to_text(b""), "")

    def test_english_only_keeps_the_english_part(self):
        self.services("I have chest pain since yesterday والله", "")
        self.assertEqual(listen.to_text(b""), "I have chest pain since yesterday")
        for said in ("Yes.", "pain level 3", "3", "It's in my café, “ok”"):
            self.assertEqual(listen.english_only(said), said)

    def test_google_unsure_is_ignored(self):
        import speech_recognition as sr

        def google(recognizer, audio, language, show_all):
            self.assertEqual(language, "en-US")
            return {"alternative": [{"transcript": answer, "confidence": confidence}]}
        with mock.patch.object(sr.Recognizer, "recognize_google", google):
            answer, confidence = "yes please", 0.92
            self.assertEqual(listen._google(b"\0\0" * 1600), "yes please")
            answer, confidence = "the fish on a tram", 0.31
            self.assertEqual(listen._google(b"\0\0" * 1600), "")

    def test_gemini_heard_nothing(self):
        answer = types.SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"candidates": [{}]})
        with mock.patch("requests.post", lambda *a, **k: answer), mock.patch.object(config, "GEMINI_KEY", "x"):
            self.assertEqual(listen.to_text(b""), "")


class Speaking(unittest.TestCase):
    def setUp(self):
        self.used = []
        for p in (mock.patch("sys.stderr"), mock.patch.object(config, "SPEAK", True)):
            p.start()
            self.addCleanup(p.stop)

    def voice(self, name, works):
        def fn(text, stop):
            self.used.append(name)
            if not works:
                raise OSError("no internet")
        fn.__name__ = "_" + name
        return fn

    def test_the_next_voice_takes_over(self):
        with mock.patch.object(speech, "VOICES", {"google": (self.voice("google", False), self.voice("offline", True))}):
            self.assertTrue(speech.speak("Hello"))
        self.assertEqual(self.used, ["google", "offline"])

    def test_no_voice_at_all_is_not_a_crash(self):
        with mock.patch.object(speech, "VOICES", {"google": (self.voice("google", False),)}):
            self.assertFalse(speech.speak("Hello"))

    def test_the_arrival_line_is_made_while_driving(self):
        # 2026-12-20: the 154-letter arrival line took Google 8.9 s to make, after arriving.
        import robot, threading, time
        made, drive_done = [], threading.Event()

        def slow_google_sound(text):
            time.sleep(0.3)                  # Google making the sound
            made.append(text)
            return b"mp3"
        slow_google_sound = speech.functools.lru_cache(maxsize=4)(slow_google_sound)

        def go_to(place):
            time.sleep(0.5)                  # the drive: longer than making the sound
            self.assertEqual(made, ["Here we are: Cardiology."])   # ready before arriving
            drive_done.set()

        with mock.patch.object(speech, "_google_sound", slow_google_sound), \
                mock.patch.object(speech, "_out", lambda text, sound, stop: self.used.append(sound)), \
                mock.patch.object(config, "VOICE", "google"):
            r = robot.Robot(say=speech.speak, go_to=go_to, prepare=speech.prepare)
            start = time.monotonic()
            r.take_to("cardiology", "Here we are: Cardiology.")
            spoke_after = time.monotonic() - start
        self.assertTrue(drive_done.is_set())
        self.assertEqual(self.used, [b"mp3"])
        self.assertEqual(len(made), 1)       # made once, not again when spoken
        self.assertLess(spoke_after, 0.7)    # no 0.3 s wait for the voice on top of the drive

    def test_a_failed_preparation_is_made_again_when_spoken(self):
        calls = []

        def flaky(text):
            calls.append(text)
            if len(calls) == 1:
                raise OSError("Failed to connect")
            return b"mp3"
        with mock.patch.object(speech, "_google_sound", flaky), \
                mock.patch.object(speech, "_out", lambda text, sound, stop: self.used.append(sound)), \
                mock.patch.object(config, "VOICE", "google"):
            speech.prepare("Please have a seat.")
            self.assertTrue(speech.speak("Please have a seat."))
        self.assertEqual(self.used, [b"mp3"])
        self.assertEqual(len(calls), 2)

    def test_switched_off(self):
        with mock.patch.object(config, "SPEAK", False), \
                mock.patch.object(speech, "VOICES", {"google": (self.voice("google", True),)}):
            self.assertFalse(speech.speak("Hello"))
        self.assertEqual(self.used, [])


class Device:
    """A microphone or speaker that works for `pieces` pieces of sound, then freezes or fails."""

    def __init__(self, pieces, then):
        self.left, self.then = pieces, then
        self.unfreeze = threading.Event()

    def __enter__(self):
        return self

    def __exit__(self, *error):
        pass

    def read(self, size):
        self.use()
        return bytes(size * 2), False

    def write(self, samples):
        self.use()

    def use(self):
        self.left -= 1
        if self.left < 0 and self.then == "freeze":
            self.unfreeze.wait(20)
        elif self.left < 0:
            raise OSError(self.then)


class BrokenDevices(unittest.TestCase):
    """The robot goes on, whatever the sound devices do."""

    def setUp(self):
        for p in (mock.patch.object(speech, "FROZEN_SECONDS", 0.3), mock.patch.object(speech, "_audio", threading.Lock()),
                  mock.patch.object(config, "MIC_NAME", ""), mock.patch.object(config, "SPEAK", True), mock.patch("sys.stderr")):
            p.start()
            self.addCleanup(p.stop)

    def devices(self, mic=None, speaker=None):
        fake = types.SimpleNamespace(RawInputStream=lambda **k: mic, OutputStream=lambda **k: speaker)
        p = mock.patch.dict(sys.modules, sounddevice=fake)
        p.start()
        self.addCleanup(p.stop)
        for device in (mic, speaker):
            if device:
                self.addCleanup(device.unfreeze.set)

    def sound(self):
        import io
        import soundfile
        out = io.BytesIO()
        soundfile.write(out, np.zeros(4000, "int16"), 16000, format="WAV")
        return out.getvalue()

    def test_frozen_microphone_is_given_up_and_the_robot_can_still_speak(self):
        self.devices(mic=Device(5, "freeze"), speaker=Device(1000, "freeze"))
        with self.assertRaises(listen.NoMicrophone):
            listen.record(threading.Event())
        started = time.monotonic()
        speech._play(self.sound(), threading.Event())
        self.assertLess(time.monotonic() - started, 2)

    def test_unplugged_microphone(self):
        self.devices(mic=Device(5, "unplugged"))
        with self.assertRaises(listen.NoMicrophone):
            listen.record(threading.Event())

    def test_the_microphone_is_free_again_after_listening(self):
        self.devices(mic=Device(10 ** 6, "freeze"))
        stop = threading.Event()
        threading.Timer(0.1, stop.set).start()
        self.assertIsNone(listen.record(stop))
        self.assertTrue(speech._audio.acquire(timeout=1))

    def test_a_frozen_or_missing_speaker_moves_on_to_the_next_voice(self):
        for then in ("freeze", "no speaker"):
            self.devices(speaker=Device(1, then))
            used = []
            voices = (lambda text, stop: speech._play(self.sound(), stop), lambda text, stop: used.append("offline"))
            with mock.patch.object(speech, "VOICES", {"google": voices}), mock.patch.object(config, "VOICE", "google"):
                started = time.monotonic()
                self.assertTrue(speech.speak("Hello"))
            self.assertEqual(used, ["offline"])
            self.assertLess(time.monotonic() - started, 3)


class SpokenVisit(test_navigation.Window):
    """Whole visits where the patient speaks. The microphone and the speech service are scripted."""

    def setUp(self):
        super().setUp()
        self.microphone = queue.Queue()      # say() puts answers in, the robot hears them
        self.listening = 0

        def record(stop, on_speech=lambda: None, on_dropped=lambda: None):
            self.listening += 1
            try:
                while not stop.is_set():
                    try:
                        sound = self.microphone.get(timeout=0.01)
                    except queue.Empty:
                        continue
                    if isinstance(sound, Exception):
                        raise sound
                    on_speech()
                    return sound
            finally:
                self.listening -= 1
        self.to_text = lambda sound: sound
        for p in (mock.patch.object(config, "LISTEN", True), mock.patch.object(listen, "record", record),
                  mock.patch.object(listen, "to_text", lambda sound: self.to_text(sound)), mock.patch("sys.stderr")):
            p.start()
            self.addCleanup(p.stop)
        self.start()
        self.app.person_request()

    def state(self, *names):
        self.pump(lambda: self.app.voice.state in names)

    def say(self, text):
        self.state("listening", "missed")
        self.microphone.put(text)

    def answers(self, *forms):
        p = mock.patch.object(llm, "chat", fake_chat(list(forms), department="cardiology"))
        p.start()
        self.addCleanup(p.stop)

    def chat_text(self):
        return self.app.text.get("1.0", "end")

    KNOWN = dict(name="Omar", department="cardiology")

    def test_a_whole_visit_without_touching_the_screen(self):
        self.answers(form("chest tightness", reply="May I have your name, please?"),
                     form("chest tightness", "3 days", "2", **self.KNOWN))
        self.say("my chest feels tight")
        self.pump(lambda: "May I have your name" in self.chat_text())
        self.say("Omar, for three days, about a two")
        self.pump(lambda: "okay?" in self.chat_text())
        self.say("yes")
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.robot.goals, ["room1", "home"])
        self.assertEqual(self.spoken[:2], [prompts.GREETING, "May I have your name, please?"])
        self.assertIn("Omar, here we are.", self.spoken[-1])
        self.assertEqual(self.listening, 0)                     # the microphone is off again

    def test_speaking_and_typing_can_be_mixed(self):
        self.answers(form("chest tightness", reply="May I have your name, please?"),
                     form("chest tightness", "3 days", "2", **self.KNOWN))
        self.say("my chest feels tight")
        self.pump(lambda: "May I have your name" in self.chat_text())
        self.type("Omar, 3 days, 2")
        self.pump(lambda: "okay?" in self.chat_text())
        self.say("yes")
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.robot.goals, ["room1", "home"])

    def test_typing_switches_the_microphone_off_for_this_answer(self):
        self.state("listening")
        self.app.entry.insert(0, "my kn")
        self.state("off")
        self.pump(lambda: self.listening == 0)
        self.microphone.put("somebody talking behind the patient")
        self.wait(0.3)
        self.assertNotIn("behind", self.chat_text())
        self.assertEqual(self.app.entry.get(), "my kn")

    def test_speech_that_arrives_after_typing_started_is_dropped(self):
        wait = threading.Event()

        def slow(sound):
            wait.wait(5)
            return sound
        self.to_text = slow
        self.say("late words")
        self.state("reading")
        self.app.entry.insert(0, "m")
        wait.set()
        self.wait(0.3)
        self.assertNotIn("late words", self.chat_text())
        self.assertFalse(self.app.busy)

    def test_speech_that_is_already_on_its_way_to_the_window_is_dropped_too(self):
        self.state("listening")
        answered = self.app.voice._stop
        self.app.entry.insert(0, "m")
        self.app.heard("late words", answered)
        self.assertNotIn("late words", self.chat_text())

    def test_button_switches_listening_on_and_off(self):
        self.state("listening")
        self.app.mic_button.invoke()
        self.state("off")
        self.pump(lambda: self.app.mic_button.cget("text") == "Speak")
        self.app.mic_button.invoke()
        self.state("listening")
        self.pump(lambda: self.app.mic_button.cget("text") == "Stop")

    def test_noise_without_words_is_not_sent(self):
        self.say("")
        self.state("missed")
        self.pump(lambda: "didn't catch" in self.app.voice_line.cget("text"))
        self.assertFalse(self.app.visit.first_message)

    def test_one_lost_connection_asks_the_patient_to_say_it_again(self):
        self.answers(form("chest tightness", reply="May I have your name, please?"))
        tries = [listen.NoInternet(), "my chest feels tight"]

        def unsteady(sound):
            result = tries.pop(0)
            if isinstance(result, Exception):
                raise result
            return result
        self.to_text = unsteady
        self.say("sound")
        self.state("missed")
        self.say("sound")
        self.pump(lambda: "May I have your name" in self.chat_text())

    def test_no_internet_at_all_leaves_typing(self):
        def dead(sound):
            raise listen.NoInternet()
        self.to_text = dead
        self.say("sound")
        self.state("missed")
        self.say("sound")
        self.state("broken")
        self.check_in()
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.robot.goals, ["room1", "home"])

    def test_without_a_microphone_typing_still_works(self):
        self.say(listen.NoMicrophone("none"))
        self.state("broken")
        self.check_in()
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.robot.goals, ["room1", "home"])

    def test_microphone_unplugged_while_listening(self):
        self.say(OSError("device gone"))
        self.state("broken")

    def test_nobody_is_cut_off_while_speaking(self):
        wait = threading.Event()
        self.to_text = lambda sound: wait.wait(5) and ""
        self.say("a long answer")
        self.pump(lambda: "One moment" in self.app.voice_line.cget("text"))
        self.app.last_typed -= 60
        self.wait(0.3)
        self.assertTrue(self.app.active)
        wait.set()                                              # it was only noise: the person is gone
        self.pump(lambda: not self.app.active)
        self.pump(lambda: self.listening == 0)

    def test_spoken_emergency_never_drives(self):
        with mock.patch.object(config, "EMERGENCY_WAIT_SECONDS", 0.5):    # no nurse answers here
            self.say("my husband is not breathing")
            self.pump(lambda: not self.app.active)
        self.assertEqual(self.robot.goals, [])
        self.assertIn(prompts.EMERGENCY_REPLY, self.spoken)


if __name__ == "__main__":
    unittest.main()
