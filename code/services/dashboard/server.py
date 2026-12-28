"""The nurses' station: emergency alerts and today's check-ins.

    python services/dashboard/server.py        then open http://127.0.0.1:8765
    on the robot, start.sh starts it with MediGuide: https://<robot>:8765/ from any computer on its Wi-Fi

Until a nurse accepts an emergency, a red screen covers the page and beeps. A nurse accepts by
choosing her or his name and typing her or his password (nurses.py sets them up); the robot then
tells the patient that nurse's name. With PAGE_CERT and PAGE_KEY (start.sh) the page is https, so
the passwords never cross the Wi-Fi in plain text.

Reads the same files the robot writes (services/agent/logs). Uses only the Python
standard library. Emergency alerts flash and beep until a staff member acknowledges them.
"""
import json
import os
import re
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "agent"))
import pageserver                   # noqa: E402
import records                      # noqa: E402
import nurses                       # noqa: E402
from llm import config              # noqa: E402

PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>MediGuide nurses' station</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  :root { --page:#f4f6f8; --surface:#fff; --ink:#191919; --muted:#5f6b76; --line:#e3e7eb; --soft:#f1f4f6;
          --red:#c4201f; --redbg:#fdf0ef; --redline:#f1b5b0; --accent:#1f6fd1; --accentbg:#eaf2fc;
          --good:#0a8a1f; --goodbg:#e9f6eb; --warn:#8a5a00; --warnbg:#fdf3dc; --serious:#b4410f; --seriousbg:#fdece3; }
  @media (prefers-color-scheme: dark) {
    :root { --page:#0b0b0b; --surface:#191919; --ink:#efefef; --muted:#9c9c9c; --line:#303030; --soft:#222;
            --red:#eb6263; --redbg:#2b1515; --redline:#6b2a2a; --accent:#5aa2f0; --accentbg:#16263a;
            --good:#53c556; --goodbg:#142916; --warn:#fbb315; --warnbg:#2d2410; --serious:#f18a59; --seriousbg:#2e1a10; }
  }
  * { box-sizing:border-box; }
  body { margin:0; font:15px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif; color:var(--ink); background:var(--page); }
  header { position:sticky; top:0; z-index:5; display:flex; align-items:center; gap:16px; flex-wrap:wrap;
           padding:12px 24px; background:var(--surface); border-bottom:1px solid var(--line); }
  .brand { display:flex; align-items:center; gap:10px; margin-right:auto; }
  .logo { width:34px; height:34px; border-radius:9px; background:var(--accent); color:#fff; display:grid; place-items:center; font-weight:700; font-size:20px; }
  h1 { font-size:18px; margin:0; line-height:1.1; } .sub { color:var(--muted); font-size:12.5px; }
  .clock { font-size:22px; font-weight:600; font-variant-numeric:tabular-nums; }
  .pill { display:inline-flex; align-items:center; gap:6px; padding:5px 10px; border-radius:999px; background:var(--soft);
          color:var(--muted); font-size:13px; white-space:nowrap; }
  .dot { width:8px; height:8px; border-radius:50%; background:var(--muted); flex:none; }
  .pill.ok .dot { background:var(--good); } .pill.bad { background:var(--redbg); color:var(--red); } .pill.bad .dot { background:var(--red); }
  .sound { display:inline-flex; align-items:center; gap:6px; font-size:13px; color:var(--muted); cursor:pointer; }
  main { max-width:1240px; margin:0 auto; padding:20px 24px 40px; }
  .banner { display:none; align-items:center; gap:10px; background:var(--red); color:#fff; padding:12px 16px; border-radius:10px;
            font-weight:600; font-size:16px; margin-bottom:16px; }
  .banner.on { display:flex; animation:pulse 1s infinite alternate; }
  @keyframes pulse { from { opacity:1 } to { opacity:.8 } }
  .tiles { display:grid; grid-template-columns:repeat(7, minmax(0, 1fr)); gap:10px; margin-bottom:20px; }
  @media (max-width:1000px) { .tiles { grid-template-columns:repeat(4, minmax(0, 1fr)); } }
  @media (max-width:560px) { .tiles { grid-template-columns:repeat(2, minmax(0, 1fr)); } }
  .tiles .gap { grid-column:span 1; }
  .tile { background:var(--surface); border:1px solid var(--line); border-radius:12px; padding:10px 14px; text-align:left; min-width:0;
          font:inherit; color:inherit; }
  button.tile { cursor:pointer; } button.tile:hover { border-color:var(--accent); }
  button.tile.sel { border-color:var(--accent); background:var(--accentbg); box-shadow:inset 0 0 0 1px var(--accent); }
  .tile { display:flex; flex-direction:column; justify-content:space-between; gap:2px; }
  .tile .label { color:var(--muted); font-size:13px; line-height:1.25; }
  .tile .value { font-size:28px; font-weight:600; line-height:1.15; font-variant-numeric:tabular-nums; }
  .tile.alarm { border-color:var(--red); background:var(--redbg); } .tile.alarm .value, .tile.alarm .label { color:var(--red); }
  .grid { display:grid; grid-template-columns:minmax(0, 1fr) 330px; gap:18px; align-items:start; }
  @media (max-width:1100px) { .grid { grid-template-columns:1fr; } #emsec { order:-1; } }   /* one column: emergencies first */
  section { background:var(--surface); border:1px solid var(--line); border-radius:12px; overflow:hidden; }
  .shead { display:flex; align-items:center; gap:10px; flex-wrap:wrap; padding:12px 16px; border-bottom:1px solid var(--line); }
  h2 { font-size:15px; margin:0 auto 0 0; }
  .count { color:var(--muted); font-weight:400; }
  input[type=search] { font:inherit; font-size:14px; padding:7px 10px; border:1px solid var(--line); border-radius:8px;
                       background:var(--surface); color:var(--ink); width:200px; }
  table { width:100%; border-collapse:collapse; }
  th, td { text-align:left; padding:10px 10px; border-bottom:1px solid var(--line); vertical-align:top; font-size:14px; }
  th { color:var(--muted); font-weight:600; font-size:12.5px; background:var(--soft); white-space:nowrap; }
  th:first-child, td:first-child { padding-left:16px; } td:first-child { white-space:nowrap; }
  tr:last-child td { border-bottom:0; }
  tr.new td { animation:newrow 3s ease-out; }
  @keyframes newrow { from { background:var(--accentbg); } to { background:transparent; } }
  .t { font-variant-numeric:tabular-nums; font-weight:600; } .ago { color:var(--muted); font-size:12.5px; }
  .who { font-weight:600; white-space:nowrap; } .note { color:var(--muted); font-size:12.5px; }
  .newtag { display:inline-block; margin-left:6px; padding:1px 6px; border-radius:6px; background:var(--accent); color:#fff; font-size:11px; font-weight:700; vertical-align:2px; }
  .dept { white-space:nowrap; }
  .sev { display:inline-flex; align-items:center; gap:5px; padding:2px 9px; border-radius:999px; font-size:13px; font-weight:600; white-space:nowrap; }
  .sev.low { background:var(--goodbg); color:var(--good); } .sev.medium { background:var(--warnbg); color:var(--warn); }
  .sev.high { background:var(--seriousbg); color:var(--serious); } .sev.other { background:var(--soft); color:var(--muted); font-weight:400; white-space:normal; }
  .empty { color:var(--muted); padding:22px 16px; text-align:center; }
  .alerts { padding:4px 12px 12px; }
  .card { border:1px solid var(--line); border-radius:10px; padding:12px 14px; margin-top:10px; }
  .card.open { border-color:var(--red); background:var(--redbg); }
  .card .top { display:flex; justify-content:space-between; gap:10px; }
  .reason { font-weight:600; font-size:15px; } .meta { color:var(--muted); font-size:12.5px; }
  .said { margin:6px 0 2px; font-size:14px; }
  .ack { color:var(--good); font-size:13px; font-weight:600; white-space:nowrap; }
  .waiting { color:var(--red); font-size:13px; font-weight:700; white-space:nowrap; }
  details { margin-top:6px; } summary { cursor:pointer; color:var(--muted); font-size:13px; }
  pre { white-space:pre-wrap; background:var(--soft); padding:10px; border-radius:6px; font-family:inherit; font-size:13px; line-height:1.45; margin:6px 0 0; }
  .foot { color:var(--muted); font-size:12.5px; margin-top:18px; }
  .block { position:fixed; inset:0; z-index:10; display:none; align-items:center; justify-content:center; padding:20px;
           background:rgba(180,35,24,.95); animation:redpulse 1s infinite alternate; }
  @keyframes redpulse { from { background:rgba(180,35,24,.95) } to { background:rgba(120,20,14,.95) } }
  .block.on { display:flex; }
  .block .box { background:#fff; color:#191919; border-radius:14px; width:100%; max-width:560px; padding:22px 24px; }
  .block .tag { color:#c4201f; font-weight:700; letter-spacing:.04em; font-size:13px; }
  .block .reason { font-size:24px; margin:6px 0 4px; }
  .block .meta { color:#5f6b76; font-size:14px; }
  .block .said { font-size:17px; }
  .block label { display:block; margin:16px 0 6px; font-size:14px; color:#5f6b76; }
  .block input, .block select { font:inherit; font-size:18px; width:100%; padding:10px 12px; border:1px solid #d9dee3; border-radius:8px; background:#fff; color:#191919; }
  .block .need { border-color:#c4201f; outline:2px solid #fdf0ef; }
  .block .err { color:#c4201f; font-size:14px; min-height:20px; margin-top:8px; }
  .block button { width:100%; margin-top:14px; font:inherit; font-size:20px; font-weight:600; padding:14px; border:0; border-radius:8px; background:#c4201f; color:#fff; cursor:pointer; }
  .block .more { margin-top:10px; color:#5f6b76; font-size:13px; text-align:center; }
</style></head><body>
<div id="block" class="block" role="alertdialog" aria-modal="true" aria-labelledby="breason"><div class="box">
  <div class="tag">⚠ EMERGENCY: A PATIENT NEEDS A NURSE NOW</div>
  <div class="reason" id="breason"></div>
  <div class="meta" id="bmeta"></div>
  <div class="said" id="bsaid"></div>
  <label for="bme">Your name (the robot tells the patient)</label>
  <select id="bme"></select>
  <label for="bpw">Your password</label>
  <input id="bpw" type="password" autocomplete="current-password">
  <div class="err" id="berr" role="alert"></div>
  <button id="bgo">I'm coming</button>
  <div class="more" id="bmore"></div>
</div></div>
<header>
  <div class="brand"><div class="logo">+</div><div><h1>MediGuide nurses' station</h1><div class="sub" id="date"></div></div></div>
  <span class="pill" id="robot" title="The robot's state, from its control page"><span class="dot"></span><span id="robottext">robot: checking…</span></span>
  <span class="pill" id="conn"><span class="dot"></span><span id="status">connecting…</span></span>
  <label class="sound"><input type="checkbox" id="sound" checked> Alert sound</label>
  <div class="clock" id="clock"></div>
</header>
<main>
  <div id="banner" class="banner" role="status"></div>
  <div class="tiles" id="tiles"></div>
  <div class="grid">
    <section aria-labelledby="ch">
      <div class="shead"><h2 id="ch">Check-ins <span class="count" id="chcount"></span></h2>
        <input type="search" id="q" placeholder="Search name or reason" aria-label="Search check-ins"></div>
      <div id="checkins"></div>
    </section>
    <section aria-labelledby="eh" id="emsec">
      <div class="shead"><h2 id="eh">Emergencies <span class="count" id="emcount"></span></h2></div>
      <div class="alerts" id="alerts"></div>
    </section>
  </div>
  <p class="foot">When an emergency comes in, a red screen covers this page and beeps until a nurse chooses her or his name, types her or his password and presses "I'm coming". That nurse is then responsible for the patient, and the robot tells the patient the nurse's name. Everything here is deleted automatically after __HOURS__ hours. Click anywhere once so the browser allows the alert sound.</p>
</main>
<script>
const $ = id => document.getElementById(id);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const DEPTS = ["cardiology", "orthopedics", "internal medicine", "pediatrics"];
const title = s => String(s || "").replace(/\b\w/g, c => c.toUpperCase());
let audio, filter = "", lastCheckins = [], lastAlerts = [], seen = null, lastKey = "", drawnAt = 0;

function beep() {
  if (!$("sound").checked) return;
  try {
    audio = audio || new AudioContext();
    [0, .35, .7].forEach(t => { const o = audio.createOscillator(), g = audio.createGain();
      o.frequency.value = 880; o.connect(g); g.connect(audio.destination);
      g.gain.setValueAtTime(.2, audio.currentTime + t); o.start(audio.currentTime + t); o.stop(audio.currentTime + t + .2); });
  } catch (e) {}
}
function ago(ts) {
  const m = Math.floor((Date.now() / 1000 - ts) / 60);
  if (m < 1) return "just now";
  if (m < 60) return m + " min ago";
  const h = Math.floor(m / 60);
  return h + " h " + (m % 60 ? (m % 60) + " min " : "") + "ago";
}
// How bad, as the patient said it: "2", "7 out of 10", "mild", "really bad"... -> low / medium / high
function severity(s) {
  const t = String(s || "").toLowerCase().trim();
  if (!t) return null;
  const n = t.match(/\d+(\.\d+)?/);
  if (n) {
    const v = parseFloat(n[0]), ten = /10/.test(t.slice(n.index + n[0].length)) || v > 3;
    const lvl = ten ? (v <= 3 ? "low" : v <= 6 ? "medium" : "high") : (v <= 1 ? "low" : v <= 2 ? "medium" : "high");
    return {lvl, text: t};
  }
  if (/\b(mild|low|slight|little|light|not (too |that )?bad|minor)\b/.test(t)) return {lvl: "low", text: t};
  if (/\b(moderate|medium|middle|average|so-so|okay|ok)\b/.test(t)) return {lvl: "medium", text: t};
  if (/\b(severe|high|strong|terrible|unbearable|worst|very|really|extreme|bad|a lot|intense)\b/.test(t)) return {lvl: "high", text: t};
  return {lvl: "other", text: t};
}
const SEV = {low: "● Low", medium: "▲ Medium", high: "■ High"};
function sevBadge(s) {
  const v = severity(s);
  if (!v) return `<span class="note">—</span>`;
  if (v.lvl === "other") return `<span class="sev other">${esc(s)}</span>`;
  const said = /^[1-3]$/.test(v.text) ? "" : ` title="Patient said: ${esc(s)}"`;
  return `<span class="sev ${v.lvl}"${said}>${SEV[v.lvl]}</span>`;
}

// ---- the red screen: a nurse accepts the oldest emergency ----
const bme = $("bme"), bpw = $("bpw"), berr = $("berr");
let blocking = null;
async function loadNurses() {
  try {
    const list = (await fetch("/api/nurses").then(r => r.json())).names || [];
    const keep = bme.value || localStorage.getItem("nurse") || "";
    bme.innerHTML = list.length
      ? `<option value="">choose your name</option>` + list.map(n => `<option>${esc(n)}</option>`).join("")
      : `<option value="">no nurses set up yet (nurses.py add NAME)</option>`;
    if (list.includes(keep)) bme.value = keep;
  } catch (e) {}
}
bme.addEventListener("change", () => { localStorage.setItem("nurse", bme.value); bme.classList.remove("need"); berr.textContent = ""; });
bpw.addEventListener("input", () => { bpw.classList.remove("need"); berr.textContent = ""; });
$("bgo").onclick = () => blocking && ack(blocking.id);
bpw.addEventListener("keydown", e => { if (e.key === "Enter" && blocking) ack(blocking.id); });
async function ack(id) {
  if (!bme.value) { bme.classList.add("need"); berr.textContent = "Choose your name first."; bme.focus(); return; }
  if (!bpw.value) { bpw.classList.add("need"); berr.textContent = "Type your password."; bpw.focus(); return; }
  const r = await fetch("/api/ack/" + id, {method:"POST", body: JSON.stringify({nurse: bme.value, password: bpw.value})});
  const a = await r.json().catch(() => ({}));
  if (r.ok) { bpw.value = ""; berr.textContent = ""; }
  else if (r.status === 409) { bpw.value = ""; berr.textContent = a.by + " already took this patient at " + a.time + "."; }
  else { bpw.value = ""; bpw.classList.add("need"); berr.textContent = a.error || "Not accepted."; bpw.focus(); }
  load();
}

// ---- drawing ----
function alertCard(a) {
  const facts = Object.entries(a.facts || {}).map(([k, v]) => `${esc(k)}: ${esc(v)}`).join(" · ");
  return `<div class="card ${a.acknowledged ? "" : "open"}"><div class="top"><div>
      <div class="reason">${esc(a.reason)}</div>
      <div class="meta">${esc(a.time.slice(11, 16))} · ${ago(a.ts)} · ${a.source === "keyword" ? "emergency phrase" : "AI red-flag check"}${facts ? " · " + facts : ""}</div></div>
      ${a.acknowledged ? `<div class="ack">✓ ${esc(a.acknowledged.by)}<div class="meta">coming · ${esc(a.acknowledged.time.slice(0, 5))}</div></div>` : `<div class="waiting">⚠ waiting</div>`}
    </div><div class="said">Patient said: “${esc(a.patient_said)}”</div>
    <details data-id="${esc(a.id)}"><summary>Conversation</summary><pre>${esc((a.transcript || []).join("\n"))}</pre></details></div>`;
}
function tiles(alerts, checkins) {
  const open = alerts.filter(a => !a.acknowledged).length;
  const per = d => checkins.filter(c => (c.department || "").toLowerCase() === d).length;
  const tile = (key, label, value, cls = "") => key === null
    ? `<div class="tile ${cls}"><div class="label">${label}</div><div class="value">${value}</div></div>`
    : `<button class="tile ${filter === key ? "sel" : ""}" data-f="${key}" aria-pressed="${filter === key}"><div class="label">${label}</div><div class="value">${value}</div></button>`;
  $("tiles").innerHTML =
    tile(null, open ? "⚠ Need a nurse" : "Need a nurse", open, open ? "alarm" : "") +
    tile(null, "Emergencies", alerts.length) +
    tile("", "All check-ins", checkins.length) +
    DEPTS.map(d => tile(d, title(d), per(d))).join("");
  document.querySelectorAll("#tiles button").forEach(b => b.onclick = () => { filter = filter === b.dataset.f && b.dataset.f ? "" : b.dataset.f; draw(); });
}
function draw() {
  drawnAt = Date.now();
  const opened = new Set([...document.querySelectorAll("#alerts details[open]")].map(d => d.dataset.id));
  const q = $("q").value.trim().toLowerCase();
  const rows = lastCheckins.filter(c => (!filter || (c.department || "").toLowerCase() === filter) &&
    (!q || [c.name, c.facts.complaint, c.summary].join(" ").toLowerCase().includes(q)));
  tiles(lastAlerts, lastCheckins);
  $("chcount").textContent = filter || q ? `· ${rows.length} of ${lastCheckins.length}` : `· ${lastCheckins.length}`;
  const fresh = c => Date.now() / 1000 - c.ts < 600;          // the last 10 minutes
  $("checkins").innerHTML = rows.length ? `<div style="overflow-x:auto"><table>
      <tr><th>Time</th><th>Patient</th><th>Department</th><th>Reason</th><th>How long</th><th>How bad</th></tr>` +
    rows.map(c => `<tr class="${seen && !seen.has(c.id) ? "new" : ""}" title="${esc(c.summary)}">
      <td><div class="t">${esc(c.time.slice(11, 16))}</div><div class="ago">${ago(c.ts)}</div></td>
      <td><span class="who">${esc(c.name || "No name given")}</span>${fresh(c) ? `<span class="newtag">NEW</span>` : ""}
          ${c.facts.for_other ? `<div class="note">brought by a companion</div>` : ""}</td>
      <td class="dept">${esc(title(c.department))}</td>
      <td>${esc(c.facts.complaint ? c.facts.complaint.charAt(0).toUpperCase() + c.facts.complaint.slice(1) : "—")}</td>
      <td>${esc(c.facts.duration || "—")}</td>
      <td>${sevBadge(c.facts.severity)}</td></tr>`).join("") + `</table></div>`
    : `<div class="empty">${lastCheckins.length ? "No check-ins match." : "No check-ins yet."}</div>`;
  seen = new Set(lastCheckins.map(c => c.id));
  $("emcount").textContent = lastAlerts.length ? `· ${lastAlerts.length}` : "";
  $("alerts").innerHTML = lastAlerts.length ? lastAlerts.map(alertCard).join("")
    : `<div class="empty">No emergencies in the last __HOURS__ hours.</div>`;
  document.querySelectorAll("#alerts details").forEach(d => { if (opened.has(d.dataset.id)) d.open = true; });
}
$("q").addEventListener("input", draw);

async function load() {
  try {
    const [alerts, checkins] = await Promise.all([fetch("/api/emergencies").then(r => r.json()), fetch("/api/checkins").then(r => r.json())]);
    lastAlerts = alerts; lastCheckins = checkins;
    const open = alerts.filter(a => !a.acknowledged);
    const b = $("banner");
    b.className = "banner" + (open.length ? " on" : "");
    b.textContent = open.length ? `⚠ ${open.length} emergency${open.length > 1 ? " alerts" : ""} waiting: ${open[0].reason}` : "";
    blocking = open.length ? open[open.length - 1] : null;      // the oldest first
    const block = $("block");
    if (blocking) {
      const facts = Object.entries(blocking.facts || {}).map(([k, v]) => `${k}: ${v}`).join(" · ");
      $("breason").textContent = blocking.reason;
      $("bmeta").textContent = blocking.time.slice(11) + " · " + ago(blocking.ts) + (facts ? " · " + facts : "");
      $("bsaid").textContent = "Patient said: “" + blocking.patient_said + "”";
      $("bmore").textContent = open.length > 1 ? `${open.length - 1} more waiting after this one` : "";
      if (!block.classList.contains("on")) { block.classList.add("on"); loadNurses(); (bme.value ? bpw : bme).focus(); }
    } else block.classList.remove("on");
    document.title = open.length ? `(${open.length}) EMERGENCY · MediGuide` : "MediGuide nurses' station";
    const key = JSON.stringify([alerts, checkins]);
    if (key !== lastKey || Date.now() - drawnAt > 60000) { lastKey = key; draw(); }   // "min ago" once a minute
    $("conn").className = "pill ok"; $("status").textContent = "live";
  } catch (e) { $("conn").className = "pill bad"; $("status").textContent = "not connected"; }
}
async function loadRobot() {
  const pill = $("robot");
  try {
    const r = await fetch("/api/robot").then(r => r.json());
    if (!r.ok) { pill.style.display = "none"; return; }
    pill.style.display = "";
    const broken = ["drive", "lidar"].filter(k => r[k] === false);
    const parts = [r.nav || "idle"];
    if (r.volts) parts.push(r.volts.toFixed(1) + " V" + (r.level && r.level !== "ok" ? " (" + r.level + ")" : ""));
    if (!r.mediguide) parts.push("MediGuide off");
    if (broken.length) parts.push(broken.join(" + ") + " not connected");
    pill.className = "pill " + (broken.length || !r.mediguide || (r.level && r.level !== "ok") ? "bad" : "ok");
    $("robottext").textContent = "Robot: " + parts.join(" · ");
  } catch (e) { pill.style.display = "none"; }
}
function tick() {
  const now = new Date();
  $("clock").textContent = now.toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
  $("date").textContent = now.toLocaleDateString([], {weekday: "long", day: "numeric", month: "long"});
}
tick(); setInterval(tick, 5000);
loadNurses(); load(); setInterval(load, 2000);
loadRobot(); setInterval(loadRobot, 5000);
setInterval(() => { if (blocking) beep(); }, 3000);   // every 3 s while a patient waits for a nurse
</script></body></html>"""


_FACT = {"complaint": "Reason for visit", "duration": "Duration", "severity": "Severity"}


def _with_facts(row):
    """A check-in with its facts on their own. Older ones only have the summary sentence
    ("... Reason for visit: back pain. Duration: 3 days. Severity: 2. Checked in ..."): read them from it."""
    facts = dict(row.get("facts") or {})
    summary = row.get("summary") or ""
    for key, label in _FACT.items():
        if key not in facts:
            m = re.search(re.escape(label) + r": (.*?)\.(?= [A-Z]|$)", summary)
            if m:
                facts[key] = m.group(1)
    if "for_other" not in facts and "came with a companion" in summary:
        facts["for_other"] = True
    return dict(row, facts=facts)


ROBOT_STATE = "http://127.0.0.1:8080/state"      # the robot's own control page (web_control.py)


def robot_state():
    """Where the robot is and how it is, for the bar at the top. {"ok": False} off the robot."""
    try:
        with urllib.request.urlopen(ROBOT_STATE, timeout=1.5) as r:
            s = json.load(r)
    except Exception:
        return {"ok": False}
    health, battery = s.get("health") or {}, s.get("battery_status") or {}
    return {"ok": True, "nav": s.get("nav") or "", "driving": bool(s.get("goal")),
            "volts": battery.get("volts"), "level": battery.get("level"), "mediguide": s.get("mediguide"),
            "drive": health.get("drive"), "lidar": health.get("lidar"), "imu": health.get("imu")}


class Locks:
    """After TRIES wrong passwords for one name, that name waits LOCK_SECONDS: nobody can guess a
    nurse's password by trying many."""
    TRIES, LOCK_SECONDS = 5, 60

    def __init__(self):
        self.lock = threading.Lock()
        self.fails = {}                       # name -> (wrong tries, locked until)

    def wait(self, name):
        with self.lock:
            until = self.fails.get(name, (0, 0))[1]
            return max(0, int(until - time.time() + 0.999))

    def failed(self, name):
        with self.lock:
            count = self.fails.get(name, (0, 0))[0] + 1
            self.fails[name] = (0, time.time() + self.LOCK_SECONDS) if count >= self.TRIES else (count, 0)

    def ok(self, name):
        with self.lock:
            self.fails.pop(name, None)


LOCKS = Locks()


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, kind="application/json"):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.path = self.path.split("?", 1)[0]     # "/?anything" is still the page
        if self.path == "/":
            self._send(200, PAGE.replace("__HOURS__", str(config.LOG_RETENTION_HOURS)), "text/html")
        elif self.path == "/api/emergencies":
            self._send(200, json.dumps(records.emergencies(), ensure_ascii=False))
        elif self.path == "/api/nurses":
            self._send(200, json.dumps({"names": nurses.names()}, ensure_ascii=False))
        elif self.path == "/api/checkins":
            self._send(200, json.dumps([_with_facts(r) for r in records.checkins()], ensure_ascii=False))
        elif self.path == "/api/robot":
            self._send(200, json.dumps(robot_state(), ensure_ascii=False))
        else:
            self._send(404, '{"error": "not found"}')

    def do_POST(self):
        if self.path.startswith("/api/ack/"):
            alert_id = self.path.rsplit("/", 1)[-1]
            size = min(int(self.headers.get("Content-Length") or 0), 2000)
            try:
                body = json.loads(self.rfile.read(size) or b"{}")
            except ValueError:
                body = {}
            nurse, password = str(body.get("nurse", "")), str(body.get("password", ""))
            if alert_id not in {a.get("id") for a in records.emergencies()}:   # only real alerts
                self._send(404, '{"error": "no such alert"}')
                return
            wait = LOCKS.wait(nurse)
            if wait:
                self._send(429, json.dumps({"error": f"Too many wrong passwords: try again in {wait} s."}))
                return
            if nurse not in nurses.names() or not nurses.check(nurse, password):
                LOCKS.failed(nurse)
                self._send(403, '{"error": "Wrong name or password."}')
                return
            LOCKS.ok(nurse)
            taken = records.acknowledge(alert_id, by=nurse)
            if taken.get("by") != nurse:             # someone else already took this patient
                self._send(409, json.dumps(taken, ensure_ascii=False))
                return
            self._send(200, json.dumps({"ok": True, **taken}, ensure_ascii=False))
        else:
            self._send(404, '{"error": "not found"}')

    def log_message(self, *args):        # keep the console quiet
        pass


def _purge_every_hour():
    while True:
        records.purge_old()
        time.sleep(3600)


def main():
    threading.Thread(target=_purge_every_hour, daemon=True).start()
    server, secure = pageserver.make((config.DASHBOARD_HOST, config.DASHBOARD_PORT), Handler,
                                     os.environ.get("PAGE_CERT", ""), os.environ.get("PAGE_KEY", ""))
    if not nurses.names():
        print("No nurses can accept emergencies yet: add them with  python services/dashboard/nurses.py add NAME", flush=True)
    print(f"Nurses' station: {'https' if secure else 'http'}://{config.DASHBOARD_HOST}:{config.DASHBOARD_PORT}"
          "  (Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
