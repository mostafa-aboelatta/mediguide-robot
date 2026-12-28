"""Local records: chat logs, emergency alerts and check-in summaries.

Everything stays on this computer, under services/agent/logs, and is deleted after
LOG_RETENTION_HOURS (24 h). The staff dashboard (services/dashboard/server.py) reads
the same files.

    logs/<time>_<department>_<topic>.txt   one chat log per patient
    logs/emergencies.jsonl                 one line per emergency alert, with the reason
    logs/emergency_acks.json               alerts staff have acknowledged on the dashboard
    logs/checkins.jsonl                    one line per finished check-in, with the summary
"""
import json
import os
import threading
import time
import uuid
from datetime import datetime

from llm import config

LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
EMERGENCIES = os.path.join(LOG_DIR, "emergencies.jsonl")
ACKS = os.path.join(LOG_DIR, "emergency_acks.json")
CHECKINS = os.path.join(LOG_DIR, "checkins.jsonl")
_lock = threading.Lock()


def _max_age():
    return config.LOG_RETENTION_HOURS * 3600


def _now():
    return time.time()


def _read_jsonl(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _write_jsonl(path, rows):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def _append_jsonl(path, row):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def purge_old(now=None):
    """Delete everything older than LOG_RETENTION_HOURS. Returns how many items went."""
    now = now or _now()
    cutoff = now - _max_age()
    removed = 0
    os.makedirs(LOG_DIR, exist_ok=True)
    with _lock:
        keep_files = {os.path.basename(p) for p in (EMERGENCIES, ACKS, CHECKINS)}
        for root, _, files in os.walk(LOG_DIR):
            for name in files:
                path = os.path.join(root, name)
                if name in keep_files and root == LOG_DIR:
                    continue
                if name.endswith("_running.txt"):
                    continue                      # a chat in progress
                if os.path.getmtime(path) < cutoff:
                    os.remove(path)
                    removed += 1
        for path in (EMERGENCIES, CHECKINS):
            rows = _read_jsonl(path)
            kept = [r for r in rows if r.get("ts", 0) >= cutoff]
            if len(kept) != len(rows):
                _write_jsonl(path, kept)
                removed += len(rows) - len(kept)
        if os.path.exists(ACKS):
            ids = {r["id"] for r in _read_jsonl(EMERGENCIES)}
            with open(ACKS, encoding="utf-8") as f:
                acks = json.load(f)
            live = {k: v for k, v in acks.items() if k in ids}
            if live != acks:
                with open(ACKS, "w", encoding="utf-8") as f:
                    json.dump(live, f)
    return removed


def raise_emergency(session_id, reason, source, patient_said, form, history):
    """Record an emergency alert right away; the dashboard shows it within seconds."""
    os.makedirs(LOG_DIR, exist_ok=True)
    row = {
        "id": uuid.uuid4().hex[:12],
        "ts": _now(),
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "session": session_id,
        "reason": reason,
        "source": source,                      # "keyword" or "ai"
        "patient_said": patient_said,
        "facts": {k: v for k, v in (form or {}).items()
                  if k in ("name", "complaint", "duration", "severity") and v},
        "transcript": [f"{'Robot' if m['role'] == 'bot' else 'Patient'}: {m['text']}" for m in history],
    }
    with _lock:
        _append_jsonl(EMERGENCIES, row)
    print(f"[ALERT] EMERGENCY at {row['time']}: {reason}", flush=True)
    return row


def emergencies():
    """Alerts from the last 24 h, newest first, with an 'acknowledged' flag."""
    acks = {}
    if os.path.exists(ACKS):
        with open(ACKS, encoding="utf-8") as f:
            acks = json.load(f)
    rows = _read_jsonl(EMERGENCIES)
    cutoff = _now() - _max_age()
    rows = [dict(r, acknowledged=acks.get(r["id"])) for r in rows if r.get("ts", 0) >= cutoff]
    return sorted(rows, key=lambda r: r["ts"], reverse=True)


def acknowledge(alert_id, by="staff"):
    """A nurse takes this patient. The first one keeps it: returns that acknowledgement
    ({"by", "time"}), and nobody can take a patient someone already took."""
    with _lock:
        acks = {}
        if os.path.exists(ACKS):
            with open(ACKS, encoding="utf-8") as f:
                acks = json.load(f)
        if alert_id not in acks:
            acks[alert_id] = {"by": by, "time": datetime.now().strftime("%H:%M:%S")}
            with open(ACKS, "w", encoding="utf-8") as f:
                json.dump(acks, f)
        return acks[alert_id]


def acknowledgement(session_id):
    """Who took the emergency of this visit ({"by", "time"}), or None while nobody has.
    The robot asks this while it waits with the patient (the nurses' page writes it)."""
    for alert in emergencies():
        if alert.get("session") == session_id and alert.get("acknowledged"):
            return alert["acknowledged"]
    return None


def add_checkin(session_id, department, summary, form):
    row = {"id": uuid.uuid4().hex[:12], "ts": _now(), "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "session": session_id, "department": department, "summary": summary,
           "name": (form or {}).get("name"),
           # the facts on their own too, so the nurses' page can show them in columns
           "facts": {k: v for k, v in (form or {}).items()
                     if k in ("complaint", "duration", "severity", "for_other") and v}}
    with _lock:
        _append_jsonl(CHECKINS, row)
    return row


def checkins():
    cutoff = _now() - _max_age()
    return sorted((r for r in _read_jsonl(CHECKINS) if r.get("ts", 0) >= cutoff),
                  key=lambda r: r["ts"], reverse=True)
