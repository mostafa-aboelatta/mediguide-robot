"""The software team's timing log: separate from the hospital records, no patient words."""
import json
import os
import shutil
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

os.environ["DEBUG_LOG"] = "0"
os.environ["USAGE_LIMITS"] = "0"   # fake requests come hundreds a second: no free-tier counting

import debuglog
import listen
import llm
import records
import speech
from llm import config


class DebugLog(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        for p in (mock.patch.object(debuglog, "DIR", self.dir), mock.patch.dict(os.environ, {"DEBUG_LOG": "1"}),
                  mock.patch("sys.stderr")):
            p.start()
            self.addCleanup(p.stop)
        debuglog.new_visit("abc123xyz")

    def rows(self):
        with open(os.path.join(self.dir, "latency.jsonl"), encoding="utf-8") as f:
            return [json.loads(line) for line in f]

    def readable(self):
        with open(os.path.join(self.dir, "latency.log"), encoding="utf-8") as f:
            return f.read()

    def test_apart_from_the_hospital_records(self):
        self.assertNotEqual(os.path.abspath(debuglog.DIR), os.path.abspath(records.LOG_DIR))
        default = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(debuglog.__file__)))),
                               "debug_logs")
        self.assertFalse(os.path.abspath(default).startswith(os.path.abspath(records.LOG_DIR)))

    def test_speech_to_text_is_timed_without_the_words(self):
        def gemini(sound):
            raise RuntimeError("429 quota")
        with mock.patch.object(listen, "_gemini", gemini), mock.patch.object(listen, "_google", lambda s: "my knee hurts"):
            gemini.__name__ = "_gemini"
            listen._google.__name__ = "_google"
            self.assertEqual(listen.to_text(b"\0\0" * 16000), "my knee hurts")
        failed, ok = self.rows()
        self.assertEqual((failed["step"], failed["service"], failed["ok"], failed["key"]), ("stt", "gemini", False, "GEMINI_API_KEY"))
        self.assertEqual(failed["model"], config.GEMINI_STT_MODEL)
        self.assertEqual((ok["service"], ok["ok"], ok["words"], ok["speech_s"], ok["visit"]), ("google", True, 3, 1.0, "abc123"))
        self.assertNotIn("knee", self.readable())                 # never the patient's words

    def test_each_model_try_is_timed_with_its_key_name(self):
        calls = []

        def create(**kw):
            calls.append(kw["model"])
            if len(calls) == 1:
                raise RuntimeError("busy")
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=types.SimpleNamespace(content="hi"))])
        client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))
        providers = {"gemini": {"key": "secret-key", "url": "u", "models": ["m1", "m2"]}}

        def next_turn():
            return llm.chat([{"role": "user", "content": "x"}])
        with mock.patch.object(config, "PROVIDERS", providers), mock.patch.object(config, "LLM_PROVIDER", "gemini"), \
                mock.patch.object(llm, "_client", lambda name: client):
            self.assertEqual(next_turn(), "hi")
        failed, ok = self.rows()
        self.assertEqual((failed["model"], failed["ok"], ok["model"], ok["ok"]), ("m1", False, "m2", True))
        self.assertEqual((ok["key"], ok["purpose"]), ("GEMINI_API_KEY", "next_turn"))
        self.assertNotIn("secret-key", self.readable() + json.dumps(self.rows()))

    def test_the_wait_from_the_patient_to_the_robots_reply(self):
        played = []
        debuglog.patient_done()
        with mock.patch.object(speech, "OUTPUT", lambda text, sound, stop: played.append(sound)), \
                mock.patch.object(speech, "_google_sound", lambda text: b"mp3"), mock.patch.object(config, "SPEAK", True), \
                mock.patch.object(config, "VOICE", "google"):
            self.assertTrue(speech.speak("Hello Sara."))
            self.assertTrue(speech.speak("Second sentence."))
        first, second = self.rows()
        self.assertEqual((first["step"], first["service"], first["chars"]), ("tts", "google", 11))
        self.assertIsInstance(first["reply_wait_ms"], int)
        self.assertNotIn("reply_wait_ms", second)                # only the first sentence after an answer
        self.assertIn("play_ms", second)
        self.assertNotIn("Sara", self.readable())

    def test_off_and_never_breaks_a_visit(self):
        with mock.patch.dict(os.environ, {"DEBUG_LOG": "0"}):
            debuglog.event("ai", "gemini")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "latency.log")))
        with mock.patch.object(debuglog, "DIR", os.path.join(self.dir, "latency.log", "x")):
            open(os.path.join(self.dir, "latency.log"), "w").close()
            debuglog.event("ai", "gemini")                       # can't make the folder: no exception

    def test_cut_at_the_size_limit(self):
        with mock.patch.object(debuglog, "MAX_BYTES", 300):
            for _ in range(5):
                debuglog.event("ai", "gemini", "m", ms=5)
        self.assertTrue(os.path.exists(os.path.join(self.dir, "latency.log.1")))


if __name__ == "__main__":
    unittest.main()
