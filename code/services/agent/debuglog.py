"""Timing log for the software team: where the waiting time of each answer goes.

Not a hospital record: nurses and patients never see it, and it holds no patient words (only
which service and model ran, how long it took, and whether it worked). It is kept apart from
the visit logs and check-ins (services/agent/logs):

    <mediguide>/debug_logs/latency.log     one readable line per step
    <mediguide>/debug_logs/latency.jsonl   the same, one JSON object per line (for scripts)

Each file is cut at about 5 MB (the old part is kept as .1). DEBUG_LOG=0 in .env turns it off.

Steps:
    stt   speech to text: service, model, key name, ms, seconds of speech, words heard
    ai    one call to a language model: provider, model, key name, ms, what it was for
    tts   the robot's voice: ms to make the sound, ms to play it on the device, and
          reply_wait_ms = from the moment the patient stopped speaking (or sent a typed
          answer) until the robot started to say its reply
"""
import json
import os
import sys
import threading
import time
from datetime import datetime

DIR = os.environ.get("DEBUG_LOG_DIR") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "debug_logs")
MAX_BYTES = 5_000_000

_lock = threading.Lock()
visit = "-"                 # the current visit's short id (the first 6 letters of its session)
_patient_done = None        # time.monotonic() when the patient's last answer ended


def enabled():
    return os.environ.get("DEBUG_LOG", "1") != "0"


def new_visit(session):
    global visit, _patient_done
    visit, _patient_done = (session or "-")[:6], None


def patient_done(keep=False):
    """The patient finished an answer: the time until the robot answers starts now.
    keep=True: only if no time was set yet (a spoken answer is timed from the end of the speech)."""
    global _patient_done
    if not (keep and _patient_done is not None):
        _patient_done = time.monotonic()


def reply_wait_ms():
    """ms since the patient's answer ended (once; None if nothing was waiting)."""
    global _patient_done
    start, _patient_done = _patient_done, None
    return None if start is None else round((time.monotonic() - start) * 1000)


def ms_since(start):
    return round((time.monotonic() - start) * 1000)


def event(step, service, model="", key="", ms=0, ok=True, **extra):
    """Write one step. Never raises: the log must not break a visit."""
    if not enabled():
        return
    try:
        now = datetime.now()
        row = {"time": now.isoformat(timespec="milliseconds"), "visit": visit, "step": step,
               "service": service, "model": model, "key": key, "ms": round(ms), "ok": ok}
        row.update({k: v for k, v in extra.items() if v is not None})
        what = service + ("/" + model if model else "")
        more = "  ".join(f"{k}={v}" for k, v in extra.items() if v is not None)
        line = (f"{now:%Y-%m-%d %H:%M:%S.%f}"[:-3] + f"  visit {visit}  {step:<4} {what:<45} {round(ms):>6} ms  "
                + ("ok    " if ok else "FAILED") + (f"  key={key}" if key else "") + (f"  {more}" if more else ""))
        with _lock:
            os.makedirs(DIR, exist_ok=True)
            for name, text in (("latency.log", line), ("latency.jsonl", json.dumps(row, ensure_ascii=False))):
                path = os.path.join(DIR, name)
                if os.path.exists(path) and os.path.getsize(path) > MAX_BYTES:
                    os.replace(path, path + ".1")
                with open(path, "a", encoding="utf-8") as f:
                    f.write(text + "\n")
    except Exception as e:
        print(f"[debuglog] could not write: {type(e).__name__}: {e}", file=sys.stderr)
