"""Offline tests for usage.py: MediGuide stays under Google's free-tier limits.

Run from services/agent:  python -m unittest test_usage -v
"""
import os
os.environ["DEBUG_LOG"] = "0"     # tests never write the real debug log
import json
import tempfile
import types
import unittest
from datetime import datetime
from unittest import mock

for k in ("GEMINI_API_KEY", "GROQ_API_KEY"):
    os.environ.setdefault(k, "")

import listen
import llm
import usage
from llm import config

NOON = datetime(2026, 12, 19, 12, 0).timestamp()


class Limit(Exception):
    """What the openai package raises for "too many requests"."""
    status_code = 429


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.mkdtemp(prefix="mediguide_usage_")       # never the robot's real counts
        self.file = os.path.join(folder, "usage.json")
        for p in (mock.patch.object(usage, "ENABLED", True), mock.patch.object(usage, "FILE", self.file)):
            p.start()
            self.addCleanup(p.stop)
        usage.reset()
        self.addCleanup(usage.reset)


class Restart(Base):
    """Turning the robot off and on must not forget today's requests."""

    def test_todays_count_survives_a_restart(self):
        for i in range(18):                                   # gemini-3.8-flash: 20 a day
            usage.used("gemini-3.8-flash", 100, now=NOON + i * 61)
        usage.reset(reload=True)                              # MediGuide starts again
        self.assertFalse(usage.ready("gemini-3.8-flash", now=NOON + 18 * 61 + 300)[0])

    def test_a_resting_model_still_rests_after_a_restart(self):
        usage.refused("gemini-transcribe-1", "PerDay quota", now=NOON)
        usage.reset(reload=True)
        self.assertFalse(usage.ready("gemini-transcribe-1", now=NOON + 3600)[0])

    def test_counts_from_another_key_are_not_used(self):
        for i in range(18):
            usage.used("gemini-3.8-flash", 100, now=NOON + i * 61)
        with mock.patch.object(config, "GEMINI_KEY", "a-new-key-from-another-project"):
            usage.reset(reload=True)
            self.assertTrue(usage.ready("gemini-3.8-flash", now=NOON + 18 * 61 + 300)[0])

    def test_the_file_holds_no_key(self):
        with mock.patch.object(config, "GEMINI_KEY", "SECRET-KEY-123"):
            usage.used("gemini-3.1-flash-lite", 100, now=NOON)
        text = open(self.file, encoding="utf-8").read()
        self.assertNotIn("SECRET", text)
        self.assertIn("gemini-3.1-flash-lite", text)

    def test_a_broken_file_is_ignored(self):
        with open(self.file, "w") as f:
            f.write("{not json")
        usage.reset(reload=True)
        with mock.patch("sys.stderr"):
            self.assertTrue(usage.ready("gemini-3.1-flash-lite", now=NOON)[0])


class Counting(Base):
    def test_a_model_is_skipped_one_request_before_its_minute_limit(self):
        for i in range(13):                                  # gemini-3.1-flash-lite: 15 a minute
            self.assertTrue(usage.ready("gemini-3.1-flash-lite", 1000, now=NOON + i)[0])
            usage.used("gemini-3.1-flash-lite", 1000, now=NOON + i)
        self.assertTrue(usage.ready("gemini-3.1-flash-lite", now=NOON + 14)[0])       # 13 sent: one more is fine
        usage.used("gemini-3.1-flash-lite", 1000, now=NOON + 14)
        free, why = usage.ready("gemini-3.1-flash-lite", now=NOON + 15)
        self.assertFalse(free)
        self.assertIn("this minute", why)
        self.assertTrue(usage.ready("gemini-3.1-flash-lite", now=NOON + 61)[0])      # a minute later: free again

    def test_gemma_is_skipped_on_tokens_not_requests(self):
        usage.used("gemma-4-26b-a4b-it", 12_000, now=NOON)   # 16K tokens a minute
        self.assertFalse(usage.ready("gemma-4-26b-a4b-it", 3_000, now=NOON + 1)[0])
        self.assertTrue(usage.ready("gemma-4-26b-a4b-it", 1_000, now=NOON + 1)[0])

    def test_the_day_limit_and_googles_midnight(self):
        for i in range(18):                                   # gemini-3.8-flash: 20 a day
            usage.used("gemini-3.8-flash", 100, now=NOON + i * 61)
        self.assertFalse(usage.ready("gemini-3.8-flash", now=NOON + 18 * 61)[0])
        tomorrow = datetime(2026, 12, 20, 12, 0).timestamp()  # past midnight Pacific
        self.assertTrue(usage.ready("gemini-3.8-flash", now=tomorrow)[0])

    def test_a_refusal_rests_the_model_as_long_as_google_says(self):
        usage.refused("gemini-3.5-flash-lite", "429 Quota exceeded. Please retry in 37.2s.", now=NOON)
        self.assertFalse(usage.ready("gemini-3.5-flash-lite", now=NOON + 30)[0])
        self.assertTrue(usage.ready("gemini-3.5-flash-lite", now=NOON + 40)[0])

    def test_a_daily_refusal_rests_it_until_googles_new_day(self):
        usage.refused("gemini-transcribe-1", "quotaId: GenerateRequestsPerDayPerProjectPerModel-FreeTier", now=NOON)
        self.assertFalse(usage.ready("gemini-transcribe-1", now=NOON + 6 * 3600)[0])
        self.assertTrue(usage.ready("gemini-transcribe-1", now=datetime(2026, 12, 20, 12, 0).timestamp())[0])

    def test_a_model_without_known_limits_is_never_skipped(self):
        for i in range(100):
            usage.used("openai/gpt-oss-20b", 5000, now=NOON)
        self.assertTrue(usage.ready("openai/gpt-oss-20b", now=NOON)[0])


class InTheChat(Base):
    def reply(self, model):
        msg = types.SimpleNamespace(content=json.dumps({"ok": model}))
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)],
                                     usage=types.SimpleNamespace(total_tokens=2000))

    def fake_clients(self, refuse=()):
        asked = []

        def create(model, messages, **kw):
            asked.append(model)
            if model in refuse:
                raise Limit("Quota exceeded. Please retry in 20s.")
            return self.reply(model)
        client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))
        for p in (mock.patch.object(llm, "_client", lambda name: client),
                  mock.patch.object(llm, "_order", lambda: ["gemini"]),
                  mock.patch.dict(config.PROVIDERS["gemini"], {"models": ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"]})):
            p.start()
            self.addCleanup(p.stop)
        return asked

    def test_a_full_model_is_not_asked_at_all(self):
        asked = self.fake_clients()
        for _ in range(14):
            usage.used("gemini-3.1-flash-lite", 100)
        llm.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(asked, ["gemini-3.5-flash-lite"])      # no failed try, no time lost

    def test_when_every_model_looks_full_they_are_still_asked(self):
        # 2026-12-20: a burst of visits made every model look full and the robot said "I'm having
        # trouble" without asking any. The counts are estimates: asking costs little, failing a lot.
        asked = self.fake_clients()
        for model in ("gemini-3.1-flash-lite", "gemini-3.5-flash-lite"):
            for _ in range(14):
                usage.used(model, 100)
        self.assertEqual(json.loads(llm.chat([{"role": "user", "content": "hi"}])), {"ok": "gemini-3.1-flash-lite"})
        self.assertEqual(asked, ["gemini-3.1-flash-lite"])

    def test_after_a_refusal_the_next_requests_go_straight_to_the_next_model(self):
        asked = self.fake_clients(refuse={"gemini-3.1-flash-lite"})
        llm.chat([{"role": "user", "content": "hi"}])
        llm.chat([{"role": "user", "content": "hi again"}])
        self.assertEqual(asked, ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-3.5-flash-lite"])


class InTheHearing(Base):
    def test_hearing_at_its_limit_goes_straight_to_the_free_service(self):
        for _ in range(29):                                    # gemini-transcribe-1: 30 a minute
            usage.used(config.GEMINI_STT_MODEL, 300)
        asked = []

        def _gemini(sound):
            asked.append("gemini")
            return "should not be asked"

        def _google(sound):
            return "yes"
        with mock.patch.object(listen, "_gemini", _gemini), mock.patch.object(listen, "_google", _google):
            self.assertEqual(listen.to_text(b"\0\0" * 16000), "yes")
        self.assertEqual(asked, [])


if __name__ == "__main__":
    unittest.main()
