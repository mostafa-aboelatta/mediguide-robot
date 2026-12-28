"""Listen to one answer through the microphone and turn it into text.

The microphone records from the moment someone starts to speak until they are quiet for
0.8 s (quiet = well under their own voice, so background talk doesn't count). The recording is kept in memory only. It is sent to Gemini Transcribe (GEMINI_API_KEY);
if that fails, to Google's free web speech service.

    python listen.py            which microphones there are, then a test: speak and see the text
LISTEN=0 in .env turns the microphone off. MIC_NAME=... picks one (a part of its name).
"""
import base64
import collections
import io
import queue
import re
import sys
import threading
import time

import debuglog
import speech
from llm import config

RATE = 16000
FRAME = 480                 # samples in 30 ms, the piece the speech detector looks at
BEFORE = 12                 # frames kept from before the speech was noticed, so "yes" is not cut to "es"
START = 4                   # this many speech frames out of the last 10 start a recording (0.12 s: a short "two")
END = 27                    # this many quiet frames in a row end it (0.8 s: people pause to think)
MAX_FRAMES = 500            # at most 15 s
QUIETEST = 60               # ignore quieter voices: people far away. Raise it in a hall full of talking people.
# The room decides too, so noise can't hold the microphone open (2026-12-17: 18 s recorded for 6 words):
ROOM_FRAMES = 33            # the room's own loudness is measured over the last second before someone speaks
OVER_ROOM = 2.0             # a voice must be this many times louder than the room to start a recording
UNDER_VOICE = 0.3           # once they speak, sound under this part of their own voice counts as quiet
MIN_VOICE = 8               # a recording with fewer voice frames than this (0.24 s: shorter than "no") is a
                            # cough, a click or a door: it is dropped and the robot keeps listening, instead of
                            # sending it to the hearing service (a request used) and saying "I didn't catch that"


FRAMES = None               # another source of 30 ms pieces instead of this computer's microphone:
                            # FRAMES(stop) -> pieces. On the robot: the web page's (the laptop's) microphone.


class NoMicrophone(Exception):
    """The microphone cannot be used (none, blocked by Windows, or a package is missing)."""


class NoInternet(Exception):
    """The speech was recorded, but no service could turn it into text."""


# ---- the microphone ----
def _find_mic():
    """The number of the microphone called MIC_NAME, or None for the computer's default one."""
    import sounddevice as sd
    if not config.MIC_NAME:
        return None
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] and config.MIC_NAME.lower() in d["name"].lower():
            return i
    raise NoMicrophone(f"no microphone is called {config.MIC_NAME!r}")


def _frames(stop):
    """30 ms pieces of sound from the microphone until `stop` is set."""
    pieces, enough = queue.Queue(), threading.Event()

    def read():
        try:
            import sounddevice as sd
            with speech.audio_turn(), sd.RawInputStream(samplerate=RATE, blocksize=FRAME, channels=1,
                                                        dtype="int16", device=_find_mic()) as mic:
                while not (stop.is_set() or enough.is_set()):
                    pieces.put(bytes(mic.read(FRAME)[0]))
        except Exception as e:
            pieces.put(e)

    # In its own thread: a frozen or unplugged microphone must not freeze the robot.
    threading.Thread(target=read, daemon=True).start()
    try:
        while not stop.is_set():
            try:
                piece = pieces.get(timeout=speech.FROZEN_SECONDS)
            except queue.Empty:
                raise NoMicrophone("it is frozen")
            if isinstance(piece, Exception):
                raise NoMicrophone(str(piece))
            yield piece
    finally:
        enough.set()


def loudness(sound):
    """0 = silence, 300 to 3000 = someone speaking in front of the microphone.
    Some microphones add a constant to every sample (the robot's Logitech C270: about 274). That is
    not sound, so it is taken off first; otherwise even silence would count as a voice."""
    import numpy as np
    samples = np.frombuffer(sound, "int16").astype("float32")
    if not len(samples):
        return 0.0
    return float(np.sqrt(np.mean((samples - samples.mean()) ** 2)))


def record(stop, on_speech=lambda: None, frames=None, on_dropped=lambda: None):
    """Wait for someone to speak. Returns what they said (raw 16-bit sound), or None if `stop` was set."""
    try:
        import numpy                         # noqa: F401  (for loudness)
        import webrtcvad
    except ImportError as e:
        raise NoMicrophone(f"{e}. Run: python -m pip install -r requirements.txt")
    is_speech = webrtcvad.Vad(2).is_speech
    before = collections.deque(maxlen=BEFORE)
    recent = collections.deque(maxlen=10)
    room = collections.deque(maxlen=ROOM_FRAMES)  # loudness of the room before anyone spoke
    spoken = []                                   # loudness of the patient's voice while recording
    recording, quiet, floor, voiced = [], 0, QUIETEST, 0
    for frame in frames or (FRAMES or _frames)(stop):
        if stop.is_set():
            return None
        loud = loudness(frame)
        if recording:
            recording.append(frame)
            voice = is_speech(frame, RATE) and loud > floor
            if voice:
                voiced += 1
                spoken.append(loud)
                level = sorted(spoken)[len(spoken) * 3 // 4]          # their usual voice, not one shout
                floor = max(floor, UNDER_VOICE * level)              # background talk is quieter than them
            quiet = 0 if voice else quiet + 1
            if len(recording) >= MAX_FRAMES or (quiet >= END and voiced >= MIN_VOICE):
                return b"".join(recording)
            if quiet >= END:                  # too short to be a word: forget it and keep listening
                recording, spoken, quiet, voiced = [], [], 0, 0
                before.clear()
                recent.clear()
                on_dropped()                  # the page shows "speak now" again, not "I hear you"
        else:
            room.append(loud)
            floor = max(QUIETEST, OVER_ROOM * sorted(room)[len(room) // 2])   # the room's usual noise
            before.append(frame)
            recent.append(is_speech(frame, RATE) and loud > floor)
            if sum(recent) >= START:
                recording = list(before)
                voiced = sum(recent)
                on_speech()
    return None


# ---- sound to text ----
def _ogg(sound, kinds=("OPUS", "VORBIS")):
    """The recording made about 10 times smaller, so it also gets through a slow phone hotspot.
    Opus where the computer's sound library has it; the robot's (Ubuntu 18.04) only has Vorbis,
    which is a little bigger. Both are audio/ogg."""
    import numpy as np
    import soundfile as sf
    for kind in kinds:
        if not sf.check_format("OGG", kind):
            continue
        out = io.BytesIO()
        with sf.SoundFile(out, "w", RATE, 1, format="OGG", subtype=kind) as f:
            for i in range(0, len(sound), 2 * RATE):
                f.write(np.frombuffer(sound[i:i + 2 * RATE], "int16"))
        return out.getvalue()
    raise RuntimeError(f"this computer's sound library (libsndfile {sf.__libsndfile_version__}) can't make OGG")


def _gemini(sound):
    import requests
    if not config.GEMINI_KEY:
        raise RuntimeError("no GEMINI_API_KEY")
    audio = {"inlineData": {"mimeType": "audio/ogg", "data": base64.b64encode(_ogg(sound)).decode()}}
    r = requests.post(config.GEMINI_AUDIO_URL.format(model=config.GEMINI_STT_MODEL),
                      headers={"x-goog-api-key": config.GEMINI_KEY}, timeout=(3, 8),
                      json={"contents": [{"role": "user", "parts": [audio]}],
                            "generationConfig": {"audioTranscriptionConfig": {
                                "languageCodes": [config.VOICE_LANGUAGE], "customVocabulary": config.PHRASES}}})
    r.raise_for_status()
    parts = r.json()["candidates"][0].get("content", {}).get("parts", [])     # no parts: nothing was said
    return "".join(p.get("text", "") for p in parts)


def _google(sound):
    import speech_recognition as sr
    recognizer = sr.Recognizer()
    recognizer.operation_timeout = 8
    try:
        result = recognizer.recognize_google(sr.AudioData(sound, RATE, 2), language=config.VOICE_LANGUAGE,
                                             show_all=True)
    except sr.UnknownValueError:             # it heard sound, but no words
        return ""
    best = (result or {}).get("alternative", [{}])[0] if isinstance(result, dict) else {}
    if best.get("confidence", 1.0) < config.MIN_CONFIDENCE:     # mumbling or talking in the background
        print(f"[listen] ignored, not sure it was English: {best.get('transcript', '')!r}", file=sys.stderr)
        return ""
    return best.get("transcript", "")


LATIN = re.compile(r"[A-Za-z]")


def english_only(text):
    """English only: background talk in Arabic (or any other script) must not become an answer.
    Words in another script are dropped; if most of what was heard was not English, nothing counts."""
    words = text.split()
    english = [w for w in words if LATIN.search(w) and not OTHER_SCRIPT.search(w)]
    other = sum(1 for w in words if OTHER_SCRIPT.search(w))
    if other and other >= len(english):
        print(f"[listen] ignored, not English: {text!r}", file=sys.stderr)
        return ""
    return " ".join(w for w in words if not OTHER_SCRIPT.search(w))


OTHER_SCRIPT = re.compile(r"[^\x00-\x7F\u00C0-\u024F\u2018\u2019\u201C\u201D]")   # not Latin letters, digits or punctuation


def stt_tokens(sound):
    """Gemini counts about 32 tokens a second of sound, plus the request around it."""
    return int(len(sound) / (2 * RATE) * 32) + 200


def to_text(sound):
    """The words in a recording, "" if there are none. Raises NoInternet if no service answers.
    Gemini at its free-tier limit (usage.py) is skipped: the free web speech service hears it instead."""
    import usage
    for service in (_gemini, _google):
        name = service.__name__[1:]
        model, key = (config.GEMINI_STT_MODEL, "GEMINI_API_KEY") if name == "gemini" else ("web speech (free)", "")
        if name == "gemini":
            free, why = usage.ready(model, stt_tokens(sound))
            if not free:
                debuglog.event("stt", name, model, key, 0, False, error="skipped: " + why, skipped=True)
                continue
        start = time.monotonic()
        try:
            if name == "gemini":
                usage.used(model, stt_tokens(sound))        # counted when sent: Google counts refusals too
            heard = " ".join(service(sound).split())
            text = english_only(heard)
            debuglog.event("stt", name, model, key, debuglog.ms_since(start), True,
                           speech_s=round(len(sound) / (2 * RATE), 1), words=len(text.split()),
                           ignored=True if heard and not text else None)
            return text
        except Exception as e:
            if name == "gemini" and usage.is_limit(e):
                usage.refused(model, getattr(getattr(e, "response", None), "text", "") or str(e))
            print(f"[listen] {name} failed: {type(e).__name__}: {str(e)[:150]}", file=sys.stderr)
            debuglog.event("stt", name, model, key, debuglog.ms_since(start), False, error=type(e).__name__)
    raise NoInternet()


def main():
    import sounddevice as sd
    print("Microphones (put a part of the name in .env, for example MIC_NAME=C270):")
    for name in sorted({d["name"] for d in sd.query_devices() if d["max_input_channels"]}):
        print("  ", name)
    print("Using:", config.MIC_NAME or f"the computer's default one ({sd.query_devices(kind='input')['name']})")
    print("\nSay something. Ctrl+C stops.")
    while True:
        sound = record(threading.Event(), on_speech=lambda: print("  I hear you..."))
        about = f"({len(sound) / 2 / RATE:.0f} s, loudness {loudness(sound):.0f})"
        try:
            print(f"  You said: {to_text(sound) or '(no words)'}   {about}")
        except NoInternet:
            print(f"  I heard you, but the internet is too slow or off. Try again.   {about}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except NoMicrophone as e:
        print("The microphone cannot be used:", e)
