"""How much MediGuide has asked each Google model, so it can skip one that is at its free-tier limit.

Google counts three limits per model (config.MODEL_LIMITS): requests per minute, tokens per minute
and requests per day. Hitting one costs a refused request and the time it took. So before each
request llm.py and listen.py ask ready(model): a model that is about to reach a limit is skipped and
the next one is used at once.

These counts only see MediGuide's own requests on this computer. Anything else using the same Google
project (another program, the AI Studio playground) is invisible here, so a refusal from Google (429)
still happens sometimes: refused(model, message) then rests that model, for the time Google asks or,
for a daily limit, until Google's new day (midnight Pacific time).

The counts are saved in debug_logs/usage.json after every change and read back when MediGuide
starts, so turning the robot off and on doesn't forget today's requests or a resting model. The file
holds only model names, times and numbers (no patient words, no key: only a short fingerprint of it,
so counts made with another key, which is another Google project, are not carried over).
"""
import hashlib
import json
import os
import re
import sys
import threading
import time
from collections import deque
from datetime import date, datetime, timedelta, timezone

import debuglog
from llm import config

MARGIN_REQUESTS = 1       # stop this many requests before a per-minute limit (others may share it)
MARGIN_TOKENS = 0.9       # use at most this part of the tokens per minute
MARGIN_DAY = 2            # stop this many requests before the daily limit
REST_SECONDS = 60         # rest after a refusal that doesn't say how long
ENABLED = os.environ.get("USAGE_LIMITS", "1") != "0"     # the tests turn it off (they send hundreds a second)

try:
    from zoneinfo import ZoneInfo
    _PACIFIC = ZoneInfo("America/Los_Angeles")
except Exception:             # no time zone data on this computer: Pacific winter time
    _PACIFIC = timezone(timedelta(hours=-8))

_lock = threading.Lock()
_minute = {}                  # model -> deque of (time, tokens) in the last 60 s
_day = {}                     # model -> (Google's day, requests that day)
_rest = {}                    # model -> time until which it is not used
FILE = os.path.join(debuglog.DIR, "usage.json")
_loaded = False


def _key_id():
    """A short fingerprint of the Gemini key (its project's counts), never the key itself."""
    return hashlib.sha256((config.GEMINI_KEY or "").encode()).hexdigest()[:12]


def _load(now):
    """Read the saved counts once, at the first question after MediGuide starts. Caller holds _lock."""
    global _loaded
    if _loaded:
        return
    _loaded = True
    try:
        with open(FILE, encoding="utf-8") as f:
            saved = json.load(f)
        if saved.get("key") != _key_id():
            return                              # another key = another project: its counts don't apply
        for model, rows in saved.get("minute", {}).items():
            _minute[model] = deque((t, n) for t, n in rows if now - t < 60)
        for model, (day, count) in saved.get("day", {}).items():
            _day[model] = (date.fromisoformat(day), int(count))
        _rest.update({m: u for m, u in saved.get("rest", {}).items() if u > now})
    except FileNotFoundError:
        pass
    except Exception as e:                      # a broken file must never stop a visit
        print(f"[usage] could not read {FILE}: {type(e).__name__}: {e}", file=sys.stderr)


def _save():
    """Write the counts (caller holds _lock). Written to a new file first, so a power cut can't break it."""
    try:
        os.makedirs(os.path.dirname(FILE), exist_ok=True)
        data = {"key": _key_id(), "saved": time.time(),
                "minute": {m: list(q) for m, q in _minute.items() if q},
                "day": {m: [d.isoformat(), n] for m, (d, n) in _day.items()},
                "rest": dict(_rest)}
        tmp = FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, FILE)
    except Exception as e:
        print(f"[usage] could not save {FILE}: {type(e).__name__}: {e}", file=sys.stderr)


def google_day(now=None):
    """The date of Google's day: daily limits reset at midnight Pacific time."""
    return datetime.fromtimestamp(time.time() if now is None else now, _PACIFIC).date()


def _next_google_day(now):
    here = datetime.fromtimestamp(now, _PACIFIC)
    midnight = datetime.combine(here.date() + timedelta(days=1), datetime.min.time(), tzinfo=_PACIFIC)
    return midnight.timestamp()


def estimate_tokens(text_or_chars):
    """About 4 letters a token, plus room for the answer."""
    chars = text_or_chars if isinstance(text_or_chars, int) else len(text_or_chars or "")
    return chars // 4 + 400


def _window(model, now):
    q = _minute.setdefault(model, deque())
    while q and now - q[0][0] >= 60:
        q.popleft()
    return q


def ready(model, tokens=0, now=None):
    """(True, "") if the model can take this request now, else (False, why) and it is skipped."""
    if not ENABLED:
        return True, ""
    now = time.time() if now is None else now
    with _lock:
        _load(now)
        if _rest.get(model, 0) > now:
            return False, f"resting {int(_rest[model] - now)} s after Google refused it"
        limits = config.MODEL_LIMITS.get(model)
        if not limits:
            return True, ""
        rpm, tpm, rpd = limits
        q = _window(model, now)
        if len(q) >= rpm - MARGIN_REQUESTS:
            return False, f"{len(q)} of {rpm} requests this minute"
        used = sum(t for _, t in q)
        if q and used + tokens > tpm * MARGIN_TOKENS:
            return False, f"{used + tokens} of {tpm} tokens this minute"
        day, count = _day.get(model, (None, 0))
        if day == google_day(now) and count >= rpd - MARGIN_DAY:
            return False, f"{count} of {rpd} requests today"
        return True, ""


def used(model, tokens, now=None):
    """Count a request that was sent (whether it worked or not: Google counts both)."""
    if not ENABLED:
        return
    now = time.time() if now is None else now
    with _lock:
        _load(now)
        _window(model, now).append((now, max(0, int(tokens))))
        today = google_day(now)
        day, count = _day.get(model, (today, 0))
        _day[model] = (today, (count if day == today else 0) + 1)
        _save()


def refused(model, message="", now=None):
    """Google said "too many requests" (429): rest the model as long as it says, or until its new day."""
    now = time.time() if now is None else now
    message = str(message or "")
    if re.search(r"per ?day|PerDay|daily", message, re.I):
        until = _next_google_day(now)
    else:
        wait = re.search(r"retry in ([\d.]+)\s*s|retryDelay\W+(\d+)", message, re.I)
        until = now + (float(wait.group(1) or wait.group(2)) + 1 if wait else REST_SECONDS)
    if not ENABLED:
        return until
    with _lock:
        _load(now)
        _rest[model] = max(_rest.get(model, 0), until)
        _save()
    return until


def is_limit(error):
    """True for Google's "too many requests" refusal."""
    code = getattr(error, "status_code", None) or getattr(getattr(error, "response", None), "status_code", None)
    return code == 429


def reset(reload=False):
    """Forget everything in memory (tests). reload=True: read the saved file again, as after a restart."""
    global _loaded
    with _lock:
        _minute.clear()
        _day.clear()
        _rest.clear()
        _loaded = not reload
