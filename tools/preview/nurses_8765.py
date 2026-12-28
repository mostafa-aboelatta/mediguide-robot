"""The nurses' station on this laptop, for screenshots: http://localhost:8765/ (plain http).
Everything is pretend and kept in a scratch folder (never the real records or nurses):
one emergency waiting (the red screen), one check-in, and two nurses, Mona and Sara.
Their test passwords are below, for the screenshots only. Accepting the alert clears the red screen."""
import os, runpy, sys, tempfile
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "code")
d = tempfile.mkdtemp(prefix="nurses_preview_")
os.environ.update(DASHBOARD_HOST="127.0.0.1", DASHBOARD_PORT="8765", NURSES_FILE=os.path.join(d, "nurses.json"))
os.environ.pop("PAGE_CERT", None); os.environ.pop("PAGE_KEY", None)
sys.path.insert(0, os.path.join(ROOT, "services", "agent")); sys.path.insert(0, os.path.join(ROOT, "services", "dashboard"))
import records, nurses
records.LOG_DIR = d
records.EMERGENCIES, records.ACKS, records.CHECKINS = (os.path.join(d, n) for n in ("emergencies.jsonl", "emergency_acks.json", "checkins.jsonl"))
nurses.add("Mona", "preview-mona")
nurses.add("Sara", "preview-sara")
records.add_checkin("demo1", "Cardiology", "Omar, 54: chest tightness since this morning, level 2 of 3", {"name": "Omar"})
records.raise_emergency("demo2", "Chest pain with shortness of breath", "keyword", "My chest hurts and I can't breathe",
                        {"name": "Laila", "complaint": "chest pain"},
                        [{"role": "bot", "text": "Hello, I'm MediGuide. How may I help you today?"},
                         {"role": "patient", "text": "My chest hurts and I can't breathe"}])
runpy.run_path(os.path.join(ROOT, "services", "dashboard", "server.py"), run_name="__main__")
