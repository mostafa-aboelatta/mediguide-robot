"""The page as the robot's voice and ears (mediguide_robot.py: WebAudio, WebSpeaker, WebMic).

    python -m unittest test_web_audio
"""
import os
os.environ["DEBUG_LOG"] = "0"     # tests never write the real debug log
os.environ["USAGE_LIMITS"] = "0"   # fake requests come hundreds a second: no free-tier counting
import threading
import time
import unittest
from unittest import mock

import numpy as np

import listen
import mediguide_robot as robot
from test_voice import room, vowel


def pcm(*sounds):
    return np.concatenate(sounds).astype("int16").tobytes()


def send_like_the_page(mic, page, sound, every=0.15, speed=10):
    """Post the sound in pieces of 150 ms, as the page does (`speed` times faster than real time)."""
    size = int(every * listen.RATE) * 2
    for i in range(0, len(sound), size):
        mic.feed(page, sound[i:i + size])
        time.sleep(every / speed)


class OnePage(unittest.TestCase):
    def test_the_first_page_keeps_it_and_another_takes_over_when_it_is_closed(self):
        audio = robot.WebAudio()
        self.assertTrue(audio.claim("laptop", True))
        self.assertFalse(audio.claim("ipad", False))            # two devices never talk at once
        self.assertTrue(audio.claim("laptop", True))
        with mock.patch.object(robot, "AUDIO_GONE", 0.05):
            time.sleep(0.1)                                       # the laptop's page was closed
            self.assertFalse(audio.here())
            self.assertTrue(audio.claim("ipad", False))
        self.assertTrue(audio.is_owner("ipad"))
        self.assertFalse(audio.is_owner("laptop"))
        self.assertFalse(audio.mic)


    def test_a_page_with_a_microphone_takes_it_from_one_without(self):
        audio = robot.WebAudio()
        self.assertTrue(audio.claim("http page", False))        # clicked first, but it cannot record
        self.assertTrue(audio.claim("https page", True))
        self.assertFalse(audio.claim("http page", False))       # and it does not take it back
        self.assertTrue(audio.is_owner("https page"))
        self.assertFalse(audio.claim("another https page", True))   # the first one with a microphone keeps it


class Microphone(unittest.TestCase):
    def setUp(self):
        self.audio = robot.WebAudio()
        self.audio.claim("laptop", True)
        self.mic = robot.WebMic(self.audio)

    def test_only_the_owner_is_heard(self):
        self.assertFalse(self.mic.feed("ipad", b"\0" * 4000))
        self.assertTrue(self.mic.pieces.empty())

    def test_cut_into_30_ms_pieces_whatever_size_arrives(self):
        data = pcm(vowel(0.5))
        for i in range(0, len(data), 1000):                     # odd sizes, as a browser sends them
            self.mic.feed("laptop", data[i:i + 1000])
        pieces = []
        while not self.mic.pieces.empty():
            pieces.append(self.mic.pieces.get_nowait())
        self.assertTrue(all(len(p) == listen.FRAME * 2 for p in pieces))
        self.assertEqual(b"".join(pieces) + self.mic.rest, data)  # nothing lost or mixed up

    def test_a_slow_moment_on_the_wifi_drops_the_oldest_sound(self):
        self.mic.feed("laptop", pcm(room(5)))
        self.assertLessEqual(self.mic.pieces.qsize(), robot.WebMic.KEEP)

    def test_an_answer_through_the_page_is_recorded(self):
        stop = threading.Event()
        answer = pcm(room(0.5), vowel(1.5), room(2))
        with mock.patch.object(listen, "FRAMES", self.mic.frames):
            sender = threading.Thread(target=send_like_the_page, args=(self.mic, "laptop", answer))
            sender.start()
            sound = listen.record(stop)
            sender.join()
        self.assertIsNotNone(sound)
        seconds = len(sound) / 2 / listen.RATE
        self.assertGreater(seconds, 1.5 + 0.9)                  # its beginning was not cut off
        self.assertLess(seconds, 1.5 + 1.6)

    def test_listening_again_does_not_start_with_the_end_of_the_last_answer(self):
        self.mic.feed("laptop", pcm(vowel(0.5)))                # sent while the robot was reading the last answer
        stop = threading.Event()
        got = []
        with mock.patch.object(listen, "FRAMES", self.mic.frames):
            frames = listen.FRAMES(stop)
            threading.Timer(0.3, stop.set).start()
            got = list(frames)
        self.assertEqual(got, [])

    def test_right_after_the_robots_sentence_the_answer_is_kept(self):
        self.mic.sentence_over()
        self.mic.feed("laptop", pcm(vowel(0.3)))                # the patient answered at once
        stop = threading.Event()
        frames = self.mic.frames(stop)
        self.assertEqual(len(next(frames)), listen.FRAME * 2)
        stop.set()
        list(frames)

    def test_no_page_with_a_microphone_is_like_no_microphone(self):
        self.audio.claim("laptop", False)                       # an http page: it cannot record
        with mock.patch.object(listen, "FRAMES", self.mic.frames):
            with self.assertRaises(listen.NoMicrophone):
                listen.record(threading.Event())

    def test_a_few_seconds_without_the_page_is_the_wifi_and_listening_goes_on(self):
        self.audio.seen = time.time() - robot.AUDIO_GONE - 1      # no news from the page for 7 s
        stop = threading.Event()
        threading.Timer(0.4, stop.set).start()
        with mock.patch.object(listen, "FRAMES", self.mic.frames):
            self.assertIsNone(listen.record(stop))               # still listening when stopped, no error

    def test_a_page_closed_for_good_ends_listening(self):
        self.audio.seen = time.time() - robot.MIC_GONE - 1
        with mock.patch.object(listen, "FRAMES", self.mic.frames):
            with self.assertRaises(listen.NoMicrophone):
                listen.record(threading.Event())

    def test_no_page_at_all(self):
        mic = robot.WebMic(robot.WebAudio())
        with mock.patch.object(listen, "FRAMES", mic.frames):
            with self.assertRaises(listen.NoMicrophone):
                listen.record(threading.Event())

    def test_stop_ends_listening(self):
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        with mock.patch.object(listen, "FRAMES", self.mic.frames):
            t = time.time()
            self.assertIsNone(listen.record(stop))
        self.assertLess(time.time() - t, 1)


class Speaker(unittest.TestCase):
    def setUp(self):
        self.audio = robot.WebAudio()
        self.mic = robot.WebMic(self.audio)
        self.speaker = robot.WebSpeaker(self.audio, self.mic)

    def test_without_a_page_it_fails_at_once(self):
        with self.assertRaises(OSError):
            self.speaker("Hello", None, threading.Event())

    def test_the_page_plays_it_and_then_its_microphone_counts(self):
        self.audio.claim("laptop", True)
        self.mic.feed("laptop", pcm(room(0.5)))                 # sound from before the sentence ended

        def page():
            while self.speaker.current() is None:
                time.sleep(0.01)
            self.speaker.finished(self.speaker.current()["id"])
        threading.Thread(target=page).start()
        self.speaker("How long has it hurt?", b"ID3 mp3", threading.Event())
        self.assertIsNone(self.speaker.current())
        self.assertTrue(self.mic.pieces.empty())                # the answer starts clean


if __name__ == "__main__":
    unittest.main()
