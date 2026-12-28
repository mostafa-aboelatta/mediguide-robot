"""Say a sentence out loud. speak() returns once the sentence is over.

VOICE in .env picks the voice; if it fails, the next one in the line is tried:
    google    Google Translate's free voice (gTTS): no key, about 1 s before it starts   (default)
    gemini    Gemini's more natural voice: uses GEMINI_API_KEY, about 3 s, few sentences a day for free
    offline   the computer's own voice: no internet needed
SPEAK=0 in .env turns speaking off.
"""
import base64
import contextlib
import functools
import io
import shutil
import subprocess
import sys
import threading
import time

import debuglog
from llm import config

FROZEN_SECONDS = 5          # a microphone or speaker that does nothing for this long is given up
_audio = threading.Lock()


@contextlib.contextmanager
def audio_turn():
    """One sound job at a time: the robot never talks over itself or records its own voice.
    The wait has a limit, so a frozen microphone cannot keep the robot silent."""
    mine = _audio.acquire(timeout=FROZEN_SECONDS)
    try:
        yield
    finally:
        if mine:
            _audio.release()

_WINDOWS = ("[Console]::InputEncoding = [Text.Encoding]::UTF8; Add-Type -AssemblyName System.Speech; "
            "(New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak([Console]::In.ReadToEnd())")


# ---- Google voices: make the sound, then play it ----
@functools.lru_cache(maxsize=16)            # the greeting and other fixed lines are made only once
def _google_sound(text):
    from gtts import gTTS
    for attempt in (1, 2):                  # a phone hotspot drops a connection now and then: try once more
        try:                                # (2026-12-17: "Failed to connect", and the page stayed silent)
            sound = io.BytesIO()
            gTTS(text, lang=config.VOICE_LANGUAGE.split("-")[0], timeout=4).write_to_fp(sound)
            return sound.getvalue()         # mp3
        except Exception:
            if attempt == 2:
                raise
            time.sleep(0.3)


@functools.lru_cache(maxsize=16)
def _gemini_sound(text):
    import requests
    voice = {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": config.GEMINI_VOICE}}}
    r = requests.post(config.GEMINI_AUDIO_URL.format(model=config.GEMINI_TTS_MODEL),
                      headers={"x-goog-api-key": config.GEMINI_KEY}, timeout=(3, 15),
                      json={"contents": [{"role": "user", "parts": [{"text": text}]}],
                            "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": voice}})
    r.raise_for_status()
    return base64.b64decode(r.json()["candidates"][0]["content"]["parts"][0]["inlineData"]["data"])   # wav


def _play(sound, stop):
    import numpy as np
    import sounddevice as sd
    import soundfile as sf
    samples, rate = sf.read(io.BytesIO(sound), dtype="int16", always_2d=True)
    samples = np.concatenate([samples[:, :1], np.zeros((rate // 5, 1), "int16")])   # let the echo die out
    result = []

    def play():
        try:
            with audio_turn(), sd.OutputStream(samplerate=rate, channels=1, dtype="int16") as speaker:
                for i in range(0, len(samples), rate // 20):
                    if stop.is_set():
                        speaker.abort()
                        break
                    speaker.write(samples[i:i + rate // 20])
            result.append(None)
        except Exception as e:
            result.append(e)

    # In its own thread: if the speaker freezes (Bluetooth out of range), the robot must still go on.
    player = threading.Thread(target=play, daemon=True)
    player.start()
    player.join(len(samples) / rate + 2 * FROZEN_SECONDS)
    if not result:
        raise OSError("the speaker is frozen")
    if result[0]:
        raise result[0]


# Where the sound goes. None: this computer's speaker. On the robot, which has no speaker yet,
# mediguide_robot.py puts its web page here: OUTPUT(text, sound, stop) plays the sound (or, with
# sound None, says the text with the browser's own voice) and returns when it is over.
OUTPUT = None


def _out(text, sound, stop):
    if OUTPUT is None:
        _play(sound, stop)
        return
    with audio_turn():                      # the microphone must not record the robot's own voice
        OUTPUT(text, sound, stop)


def _voice(service, model, key, make, text, stop):
    """Make the sound (None: the device's own voice), play it, and note both times for the debug log."""
    start = time.monotonic()
    sound = make(text) if make else None
    made, wait = debuglog.ms_since(start), debuglog.reply_wait_ms()
    start = time.monotonic()
    _out(text, sound, stop)
    debuglog.event("tts", service, model, key, made, True, play_ms=debuglog.ms_since(start),
                   reply_wait_ms=wait, chars=len(text))


def _google(text, stop):
    _voice("google", "gTTS (Google Translate voice)", "", _google_sound, text, stop)


def _gemini(text, stop):
    _voice("gemini", config.GEMINI_TTS_MODEL, "GEMINI_API_KEY", _gemini_sound, text, stop)


# ---- the computer's own voice ----
def _command():
    if sys.platform == "win32":
        return ["powershell", "-NoProfile", "-NonInteractive", "-Command", _WINDOWS]
    if sys.platform == "darwin":
        return ["say"]
    program = shutil.which("espeak-ng") or shutil.which("espeak")
    return [program, "--stdin"] if program else None


def _offline(text, stop):
    if OUTPUT is not None:                  # the web page speaks it with the browser's voice
        _voice("browser", "the device's own voice", "", None, text, stop)
        return
    command = _command()
    if not command:
        raise OSError("no offline voice on this computer")
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    with audio_turn():
        # The text goes in through stdin, never the command line: it contains what the patient typed.
        p = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, **flags)
        p.stdin.write(text.encode("utf-8"))
        p.stdin.close()
        end = time.monotonic() + 40
        while p.poll() is None:
            if stop.is_set() or time.monotonic() > end:
                p.kill()
            time.sleep(0.05)
    if p.returncode and not stop.is_set():
        raise OSError(f"the offline voice stopped with code {p.returncode}")


VOICES = {"google": (_google, _offline), "gemini": (_gemini, _google, _offline), "offline": (_offline,)}


_MAKERS = {"google": "_google_sound", "gemini": "_gemini_sound"}
_preparing = {}                             # text -> the thread making its sound


def prepare(text):
    """Start making the sound for text now, in the background (e.g. the arrival line while the robot
    drives: 150 letters take Google ~9 s to make). speak(text) then finds it ready. Never raises:
    if it fails, speak() simply makes it again."""
    name = _MAKERS.get(config.VOICE, "_google_sound")
    if not config.SPEAK or not text:
        return

    def make():
        try:
            globals()[name](text)           # lru_cache keeps the result for speak()
        except Exception as e:
            print(f"[speech] preparing failed (it is made again when spoken): {type(e).__name__}", file=sys.stderr)
    t = threading.Thread(target=make, daemon=True)
    _preparing[text] = t
    t.start()


def speak(text, stop=None):
    """Returns True if it was spoken. Never raises: the words are on the screen anyway.
    Setting `stop` (a threading.Event) cuts the sentence off."""
    stop = stop or threading.Event()
    if not config.SPEAK:
        return False
    t = _preparing.pop(text, None)
    if t:
        t.join(timeout=15)                  # still being made (a very short drive): wait for it, not twice
    for voice in VOICES.get(config.VOICE, VOICES["google"]):
        if stop.is_set():
            return True
        try:
            voice(text, stop)
            return True
        except Exception as e:              # no internet, limit reached, no speaker, package missing...
            print(f"[speech] {voice.__name__[1:]} voice failed: {type(e).__name__}: {str(e)[:150]}", file=sys.stderr)
            debuglog.event("tts", voice.__name__[1:], ok=False, error=f"{type(e).__name__}: {str(e)[:80]}")
    return False
