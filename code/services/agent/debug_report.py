"""Turn the timing log (debug_logs/latency.jsonl) into a readable report: debug_logs/latency_report.md.

For the software team only. It runs only when you start it, never inside the web servers, so it
adds nothing to the robot while patients use it. Delete the .md (or the whole debug_logs folder)
when you are done; DEBUG_LOG=0 in .env stops the logging itself.

    python debug_report.py                  all visits in the log
    python debug_report.py --last 3         only the last 3 visits
    python debug_report.py --log FILE --out FILE
"""
import argparse
import json
import os
import statistics
from collections import OrderedDict, defaultdict
from datetime import datetime

import debuglog

SLOW_AI_MS = 3000          # an AI answer slower than this is marked
LONG_RECORDING_S = 10      # a recording longer than this: noise probably kept the microphone open


def load(path):
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
    return rows


def turns_of(rows):
    """Group one visit's rows into turns: [stt...] [ai...] tts; each spoken sentence ends a turn."""
    turns, cur = [], {"stt": [], "ai": [], "tts": []}
    for r in rows:
        cur[r["step"]].append(r)
        if r["step"] == "tts":
            turns.append(cur)
            cur = {"stt": [], "ai": [], "tts": []}
    if any(cur.values()):
        turns.append(cur)
    return turns


def ms(v):
    return "" if v is None else f"{v / 1000:.1f} s"


def stats(values):
    if not values:
        return "–", "–", "–"
    return ms(statistics.mean(values)), ms(statistics.median(values)), ms(max(values))


def report(rows, last=None):
    visits = OrderedDict()
    for r in rows:
        visits.setdefault(r.get("visit", "-"), []).append(r)
    if last:
        visits = OrderedDict(list(visits.items())[-last:])
    rows = [r for v in visits.values() for r in v]

    out = [f"# MediGuide latency report",
           "",
           f"Made {datetime.now():%Y-%m-%d %H:%M} from `debug_logs/latency.jsonl`: {len(visits)} visit(s), "
           f"{len(rows)} steps. For the software team: no patient words are in this file. Delete it when done.",
           "",
           "**How to read it.** `reply wait` is from the moment the robot decided the patient had finished "
           "speaking (or a typed answer was sent) until it handed its reply to the phone. **The patient waits "
           "longer than that**: add about 1 s of silence the robot waits for before it decides the answer is "
           "over, the time the phone's sound takes to reach the robot over Wi-Fi, and the phone's delay before "
           "it starts playing (part of `play`).",
           ""]

    # ---- summary per step ----
    waits = [r["reply_wait_ms"] for r in rows if r["step"] == "tts" and r.get("reply_wait_ms") is not None]
    out += ["## Summary", "", "| Step | Count | Average | Median | Slowest |", "|---|---|---|---|---|"]
    for step, label in (("stt", "Hearing (speech to text)"), ("ai", "AI answer (each try)"), ("tts", "Making the voice")):
        vals = [r["ms"] for r in rows if r["step"] == step and r.get("ok")]
        out.append(f"| {label} | {len(vals)} | " + " | ".join(stats(vals)) + " |")
    plays = [r["play_ms"] for r in rows if r["step"] == "tts" and r.get("play_ms") is not None]
    out.append(f"| Playing on the phone | {len(plays)} | " + " | ".join(stats(plays)) + " |")
    out.append(f"| **Reply wait** | {len(waits)} | " + " | ".join(stats(waits)) + " |")
    out.append("")

    # ---- per service / model ----
    by = defaultdict(list)
    for r in rows:
        by[(r["step"], r["service"], r.get("model", ""), r.get("key", ""))].append(r)
    out += ["## Per service and model", "",
            "`Skipped` = not asked at all, because it was at its free-tier limit (usage.py): no time lost.", "",
            "| Step | Service / model | Key | Calls | Failed | Skipped | Average (ok) | Slowest (ok) | Errors |",
            "|---|---|---|---|---|---|---|---|---|"]
    for (step, service, model, key), rs in sorted(by.items(), key=lambda kv: (kv[0][0], -len(kv[1]))):
        skipped = [r for r in rs if r.get("skipped")]
        rs = [r for r in rs if not r.get("skipped")]
        ok = [r["ms"] for r in rs if r.get("ok")]
        errors = sorted({(r.get("error") or "")[:60] for r in rs if not r.get("ok")} - {""})
        name = service + (f" / {model}" if model else "")
        out.append(f"| {step} | {name} | {key or '–'} | {len(rs)} | {len(rs) - len(ok)} | {len(skipped)} | "
                   f"{stats(ok)[0]} | {stats(ok)[2]} | {'; '.join(errors) or '–'} |")
    out.append("")

    # ---- things worth a look ----
    notes = []
    skips = defaultdict(int)
    for r in rows:
        if r.get("skipped"):
            skips[r.get("model") or r["service"]] += 1
    for model, n in sorted(skips.items()):
        notes.append(f"- {model} was skipped {n} time(s): at its free-tier limit, the next one answered instead")
    for r in rows:
        t = r["time"][11:19]
        if r.get("skipped"):
            continue
        if r["step"] == "ai" and r.get("ok") and r["ms"] > SLOW_AI_MS:
            notes.append(f"- {t} visit {r['visit']}: slow AI answer, {ms(r['ms'])} ({r['service']}/{r['model']})")
        if r["step"] == "ai" and not r.get("ok"):
            notes.append(f"- {t} visit {r['visit']}: {r['service']}/{r['model']} failed after {ms(r['ms'])}: "
                         f"{(r.get('error') or '')[:70]}")
        if r["step"] == "stt" and r.get("speech_s", 0) > LONG_RECORDING_S:
            notes.append(f"- {t} visit {r['visit']}: {r['speech_s']} s recording but {r.get('words', '?')} words: "
                         "noise probably kept the microphone open")
        if r["step"] == "stt" and r.get("ok") and r.get("words") == 0:
            notes.append(f"- {t} visit {r['visit']}: nothing understood in {r.get('speech_s')} s of sound: the robot asked again")
        if r["step"] == "stt" and r.get("ignored"):
            notes.append(f"- {t} visit {r['visit']}: answer ignored as not English")
        if r["step"] == "tts" and not r.get("ok"):
            notes.append(f"- {t} visit {r['visit']}: voice {r['service']} failed: {(r.get('error') or '')[:70]}")
    out += ["## Worth a look", ""] + (notes or ["- nothing unusual"]) + [""]

    # ---- each visit, turn by turn ----
    out += ["## Visits, turn by turn", ""]
    for visit, vrows in visits.items():
        out += [f"### Visit {visit} ({vrows[0]['time'][:16].replace('T', ' ')})", "",
                "| # | Time | Heard (tries) | Speech | Words | AI (tries) | Voice made | Reply wait | Play |",
                "|---|---|---|---|---|---|---|---|---|"]
        for i, t in enumerate(turns_of(vrows), 1):
            first = (t["stt"] or t["ai"] or t["tts"])[0]
            t = {k: [r for r in v if not r.get("skipped")] for k, v in t.items()}   # skipped cost no time
            heard = " + ".join(f"{r['service']} {ms(r['ms'])}{'' if r.get('ok') else ' ✗'}" for r in t["stt"]) or "–"
            speech = " + ".join(f"{r.get('speech_s', '')} s" for r in t["stt"] if r.get("ok")) or "–"
            words = " + ".join(str(r.get("words", "")) for r in t["stt"] if r.get("ok")) or "–"
            ai = " + ".join(f"{r['model']} {ms(r['ms'])}{'' if r.get('ok') else ' ✗'}" for r in t["ai"]) or "–"
            tts = t["tts"][0] if t["tts"] else {}
            out.append(f"| {i} | {first['time'][11:19]} | {heard} | {speech} | {words} | {ai} | "
                       f"{ms(tts.get('ms')) if tts else '–'} | {ms(tts.get('reply_wait_ms')) or '–'} | "
                       f"{ms(tts.get('play_ms')) or '–'} |")
        out.append("")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--log", default=os.path.join(debuglog.DIR, "latency.jsonl"))
    ap.add_argument("--out", default=os.path.join(debuglog.DIR, "latency_report.md"))
    ap.add_argument("--last", type=int, help="only the last N visits")
    a = ap.parse_args()
    if not os.path.exists(a.log):
        raise SystemExit(f"no timing log yet: {a.log} (it appears after the first visit)")
    text = report(load(a.log), a.last)
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(text + "\n")
    print("report written:", a.out)


if __name__ == "__main__":
    main()
