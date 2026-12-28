import json, re, sys, time, uuid
from typing import TypedDict, Optional
from langgraph.graph import StateGraph, END
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import interrupt, Command

import llm
import prompts
import records
import safety
from llm import config   # assistant/config.py: departments, emergency words, provider

MAX_QUESTIONS = 12  # safety cap so it can't ask forever (3 facts + up to 3 name asks + room for
                    # the patient's own questions: "what can you do?", "are you a robot?")

DEPARTMENTS = config.DEPARTMENTS
FORM_FIELDS = prompts.FIELDS                 # complaint, duration, severity, name: all needed before routing
KEPT_FIELDS = FORM_FIELDS                    # facts carried from turn to turn

class State(TypedDict):
    history: list
    form: dict
    reply: str
    emergency: bool
    failed: bool
    outcome: Optional[str]                   # "staff" or "left" when the patient asks for it
    done: bool
    department: Optional[str]
    turns: int
    session: str                             # thread id, so alerts and records name the patient's session
    emergency_reason: Optional[str]          # why this is an emergency (shown on the staff dashboard)
    emergency_source: Optional[str]          # "keyword" (phrase list) or "ai" (the model's red-flag check)
    confirm: Optional[str]                   # last answer to "I'll take you to X, okay?": yes / no / fix / unclear
    confirm_tries: int                       # times the patient said the summary was wrong
    unclear: int                             # times the answer to it was neither yes nor no
    confirmed: Optional[list]                # what was asked last time: the same question is never asked twice

def emergency_check(s: State):
    # Phrase list first: instant, works with no internet. "I don't have chest pain now"
    # does not count (negation-aware, see safety.py); the model still judges every message.
    phrase = safety.emergency_phrase(s["history"][-1]["text"])
    if phrase:
        return {"emergency": True, "emergency_reason": f'Said "{phrase}"', "emergency_source": "keyword"}
    return {"emergency": False}

def _department(value):
    dep = (value or "").strip().strip(".\"'*").lower()
    return dep if dep in DEPARTMENTS else None

HOW_MAY_I_HELP = re.compile(r"[^.?!]*what brings you[^.?!]*[.?!]?", re.I)

def one_question(reply, joke=False):
    """Keep only the first question (a patient should never get two at once), and ask
    why they came with the friendly words "How may I help you today?". In a joke the first
    "question" is its setup ("Why did the robot...? It had a virus!"): then nothing is cut."""
    reply = HOW_MAY_I_HELP.sub(" How may I help you today?", reply).strip()
    if joke:
        return reply
    first = reply.find("?")
    return reply[:first + 1] if first != -1 and "?" in reply[first + 1:] else reply

def extract(s: State):
    old = dict(s["form"] or {})
    name_asks = prompts.count_name_asks(s["history"])
    if name_asks >= prompts.NAME_ASK_LIMIT and not old.get("name"):
        old["name"] = prompts.DECLINED       # asked enough: stop asking, carry on with the rest
    # Every call sends the full persona, rules, conversation and known facts,
    # so whichever model answers continues exactly where the last one stopped.
    try:
        content = llm.chat(prompts.intake_messages(s["history"], old, s["turns"], MAX_QUESTIONS),
                           response_format=prompts.INTAKE_SCHEMA)
        new = json.loads(content)
    except Exception as e:                   # no key, every model failed, or bad JSON
        print(f"[intake] LLM unavailable: {e}", file=sys.stderr)
        return {"failed": True}
    form = {}
    for k in KEPT_FIELDS:                    # keep a known fact even if a new model drops it
        value = (new.get(k) or "").strip() if isinstance(new.get(k), str) else ""
        form[k] = value or old.get(k) or None
    if form["name"] and not prompts.looks_like_a_name(form["name"]):
        form["name"] = None                  # "7" answered the pain question, not the name one
        form["reply"] = prompts.name_ask(name_asks, bool(new.get("for_other")))
    form["for_other"] = bool(new.get("for_other")) or bool(old.get("for_other"))
    form["department"] = _department(new.get("department"))
    form["short_summary"] = (new.get("short_summary") or "").strip() or old.get("short_summary") or None
    said, last_asked = s["history"][-1]["text"], s["history"][-2]["text"]
    form["reply"] = prompts.contract(one_question((new.get("reply") or "").strip(), prompts.asked_for_a_joke(said)))
    if new.get("asks_departments") and not form.get("complaint"):
        form["reply"] = prompts.departments_reply()   # list from config, never made up
    # A model may give up on the name early; "declined" only counts once the
    # robot has asked NAME_ASK_LIMIT times. Until then the code asks again itself,
    # so the chat never stalls on a reply that asks nothing.
    if (form["name"] or "").lower() == prompts.DECLINED and name_asks < prompts.NAME_ASK_LIMIT:
        form["name"] = None
        form["reply"] = prompts.name_ask(name_asks, form["for_other"])
    elif form.get("complaint") and not form["name"] and "?" not in form["reply"]:
        ask = prompts.name_ask(name_asks, form["for_other"])
        # "Are you a robot?" - "Yes, I am." keeps its answer; "I understand." is just replaced.
        keep = form["reply"] and prompts.asked_a_question(said) and not new.get("guide_to")   # not a guide's "Of course."
        form["reply"] = f"{form['reply']} {ask}" if keep else ask
    # Name given in this very message: the closing greets instead of thanking.
    form["just_met"] = prompts._real_name(form["name"]) and not prompts._real_name(old.get("name"))
    guide = (new.get("guide_to") or "").strip().lower()
    if not guide and not form.get("complaint") and last_asked == prompts.departments_reply():
        picked = prompts.match_place(said)   # "Pediatrics please", right after hearing the list
        if picked in DEPARTMENTS:
            guide = picked
    wants_staff = bool(new.get("wants_staff"))
    if not form["complaint"] and ((wants_staff and prompts.wants_a_doctor(said)) or
                                  (guide and guide not in DEPARTMENTS and prompts.only_a_doctor(new.get("place_asked")))):
        # "Take me to the doctor" starts a check-in. The small backup models call staff or look for a room.
        wants_staff, guide = False, ""
        form["reply"] = prompts.TO_THE_DOCTOR + prompts.easier_ask("complaint", form, last_asked)
    if guide and guide not in prompts.guide_targets():
        # "Not found" is only said after the code checked every department and place
        # name and alias against what the person actually asked for.
        guide = prompts.match_place(new.get("place_asked"), s["history"][-1]["text"]) or "other"
    if guide == "other" or (guide and guide == config.HOME):
        # A tour, a place not on the map, or the reception the robot is standing at: don't walk
        # anywhere. The AI's own kind answer is kept when it asks something and promises no walk;
        # otherwise the code brings the person back to what the robot can do, with its next question.
        guide = ""
        if "?" not in form["reply"] or prompts.promises_to_walk(form["reply"]):
            missing = next((k for k in FORM_FIELDS if not form.get(k)), None)
            if missing == "complaint":
                ask_next = prompts.easier_ask("complaint", form, last_asked)
            elif missing == "name":
                ask_next = prompts.name_ask(name_asks, form["for_other"])
            elif missing in prompts.FACT_ASKS:
                ask_next = prompts.FACT_ASKS[missing]
            else:
                ask_next = form["reply"]
            opener = prompts.AT_RECEPTION_REDIRECT if new.get("guide_to") == config.HOME or \
                prompts.match_place(new.get("place_asked")) == config.HOME else prompts.GUIDE_REDIRECT
            form["reply"] = opener + ask_next
            last_asked = ""                 # the redirect is new wording: no "same question twice" swap
    if guide in DEPARTMENTS and form.get("complaint"):
        # "My chest feels tight, where is cardiology?" is a patient, not a visitor: check them in.
        # The small backup models mix these up, so the code decides.
        guide = ""
        missing = next((k for k in FORM_FIELDS if not form.get(k)), None)
        if "?" not in form["reply"] and missing in prompts.FACT_ASKS:
            form["reply"] = prompts.FACT_ASKS[missing]
    missing = next((k for k in FORM_FIELDS if not form.get(k)), None)
    if (missing in ("complaint",) + tuple(prompts.FACT_ASKS) and "?" not in form["reply"]
            and not (guide or wants_staff or new.get("leaving") or new.get("emergency"))):
        # It answered ("I'm a robot, built to help here.") but asked nothing: the chat must go on.
        ask = (prompts.easier_ask("complaint", form, last_asked) if missing == "complaint"
               else prompts.FACT_ASKS[missing])
        form["reply"] = f"{form['reply']} {ask}".strip()
    repeated = prompts.question_in(form["reply"]) == prompts.question_in(last_asked) != ""
    if missing and repeated and not new.get("asks_departments"):      # never the same question twice in a row
        ask = (prompts.name_ask(name_asks, form["for_other"]) if missing == "name"
               else prompts.easier_ask(missing, form, last_asked))
        if not form["reply"].endswith(ask):  # (the name ask above may already be the new wording)
            # Only the question changes: an answer to the patient's own question stays.
            form["reply"] = prompts.swap_question(form["reply"], ask, form.get("name"))
    form["guide_to"] = guide or None
    outcome = ("staff" if wants_staff else "left" if new.get("leaving")
               else "guide" if guide else None)
    out = {"form": form, "reply": form["reply"], "outcome": outcome, "emergency": bool(new.get("emergency"))}
    if s.get("confirm") == "unclear" and new.get("agrees"):
        out["confirm"] = "yes"               # a yes the word list does not know
    if out["emergency"]:
        out["emergency_reason"] = (new.get("emergency_reason") or "").strip() or "AI red-flag check"
        out["emergency_source"] = "ai"
    return out

def complete(s: State):
    f = s["form"]
    return all(f.get(k) for k in FORM_FIELDS)

def ask(s: State):
    # Pauses here. The graph resumes when the patient's answer is sent back.
    answer = interrupt(s["reply"])
    return {
        "history": s["history"] + [{"role": "bot", "text": s["reply"]},
                                   {"role": "user", "text": answer}],
        "turns": s["turns"] + 1,
        "confirm": None,
    }

def finish(s: State):
    # The patient said yes: closing message, then the robot walks them there.
    f = s["form"]
    return {"done": True, "reply": prompts.closing(s["department"], f.get("name"), f.get("for_other"))}

def choose(s: State):
    dep = s["form"].get("department")        # usually already picked in the same call as the last answer
    if not dep:
        try:
            answer = llm.chat(prompts.department_messages(s["history"], s["form"],
                                                          DEPARTMENTS, config.DEPARTMENT_HINTS),
                              response_format=prompts.DEPARTMENT_SCHEMA)
            dep = _department(json.loads(answer).get("department"))
        except Exception as e:
            print(f"[intake] LLM unavailable: {e}", file=sys.stderr)
            return llm_down_end(s)
    return {"department": dep or config.DEFAULT_DEPARTMENT}

def confirm(s: State):
    # "So it's knee pain for 3 days. I'll take you to Orthopedics, okay?" catches a
    # misunderstanding before the patient is walked anywhere.
    question = prompts.confirm_question(s["department"], s["form"])
    asked = [question, s["department"]] + [s["form"].get(k) for k in FORM_FIELDS]
    last = s.get("confirmed")
    if last and (asked[0] == last[0] or asked[1:] == last[1:]):
        question = prompts.confirm_again(s["department"], s["history"][-2]["text"])   # nothing changed: other words
    answer = interrupt(question)
    verdict = prompts.confirm_answer(answer)
    out = {"history": s["history"] + [{"role": "bot", "text": question}, {"role": "user", "text": answer}],
           "turns": s["turns"] + 1, "confirm": verdict, "confirmed": asked,
           "unclear": s.get("unclear", 0) + (verdict == "unclear")}
    if verdict == "no":
        out["confirm_tries"] = s.get("confirm_tries", 0) + 1
        if prompts.is_plain_no(answer):
            out["confirm"], out["reply"] = "fix", prompts.fix_question(s["form"])   # ask what was wrong
    if safety.emergency_phrase(answer):
        out["confirm"] = "recheck"           # "yes, but now I can't breathe"
    return out

def emergency_end(s: State):
    # Say it to the patient and alert staff on the dashboard at the same moment.
    try:
        records.raise_emergency(s.get("session"), s.get("emergency_reason") or "AI red-flag check",
                                s.get("emergency_source") or "ai", s["history"][-1]["text"],
                                s.get("form"), s["history"])
    except Exception as e:                   # an alert problem must never block the reply
        print(f"[intake] could not record the alert: {e}", file=sys.stderr)
    return {"department": "emergency", "done": True, "reply": prompts.EMERGENCY_REPLY}

def confirm_give_up(s: State):               # still wrong or unclear after a few tries: a person takes over
    return {"department": "staff", "done": True, "reply": prompts.CONFIRM_GIVE_UP}

def staff_end(s: State):                     # the patient asked for a person
    return {"department": "staff", "done": True, "reply": prompts.STAFF_REPLY}

def leave_end(s: State):                     # the patient wants to stop
    return {"department": "left", "done": True, "reply": prompts.LEAVE_REPLY}

def guide_end(s: State):                     # only wants directions: no check-in, no log
    f = dict(s["form"])
    f["guide_only"] = True
    dep = f.get("guide_to")
    return {"department": dep if dep in prompts.guide_targets() else "reception", "done": True, "form": f,
            "reply": prompts.guide_reply(dep, f.get("name"))}

def llm_down_end(s: State):                  # every model failed
    return {"department": "reception", "done": True, "reply": prompts.LLM_DOWN_REPLY}

def after_extract(s: State):
    if s.get("failed"):
        return "llm_down_end"
    if s["emergency"]:
        return "emergency_end"
    if s.get("outcome") == "staff":
        return "staff_end"
    if s.get("outcome") == "left":
        return "leave_end"
    if s.get("outcome") == "guide":
        return "guide_end"
    if s.get("confirm") == "yes":
        return "finish"
    if s.get("confirm") == "unclear" and s.get("unclear", 0) >= prompts.UNCLEAR_TRIES:
        return "confirm_give_up"
    if s["turns"] >= MAX_QUESTIONS and not s["form"].get("complaint"):
        return "confirm_give_up"             # many questions and still no idea what is wrong: a person helps
    if complete(s) or s["turns"] >= MAX_QUESTIONS:
        return "choose"
    return "ask"

def after_confirm(s: State):
    if s["confirm"] == "recheck":
        return "emergency_check"
    if s["confirm"] == "yes":
        return "finish"
    if s.get("confirm_tries", 0) >= prompts.CONFIRM_TRIES:
        return "confirm_give_up"
    if s["confirm"] == "fix":
        return "ask"                         # "Sorry about that. What did I get wrong?"
    return "emergency_check"                 # a correction ("no, it's my ankle"): read it again

g = StateGraph(State)
for name, fn in [("emergency_check", emergency_check), ("extract", extract), ("ask", ask),
                 ("choose", choose), ("confirm", confirm), ("finish", finish),
                 ("confirm_give_up", confirm_give_up), ("emergency_end", emergency_end),
                 ("staff_end", staff_end), ("leave_end", leave_end), ("guide_end", guide_end),
                 ("llm_down_end", llm_down_end)]:
    g.add_node(name, fn)
g.set_entry_point("emergency_check")
g.add_conditional_edges("emergency_check", lambda s: "emergency_end" if s["emergency"] else "extract")
g.add_conditional_edges("extract", after_extract)
g.add_edge("ask", "emergency_check")
g.add_conditional_edges("choose", lambda s: END if s.get("done") else "confirm")
g.add_conditional_edges("confirm", after_confirm)
for end in ["finish", "confirm_give_up", "emergency_end", "staff_end", "leave_end", "guide_end",
            "llm_down_end"]:
    g.add_edge(end, END)
app = g.compile(checkpointer=MemorySaver())

def new_session():
    return str(uuid.uuid4())

def greeting():
    """What the robot says first, before the patient speaks."""
    return prompts.GREETING

# ---- Sessions: reset when the patient walks away ----
_last_seen = {}                              # session id -> time of the patient's last message

def end_session(session_id):
    """Forget a conversation completely (its memory and its idle timer)."""
    _last_seen.pop(session_id, None)
    try:
        app.checkpointer.delete_thread(session_id)
    except Exception:
        pass

def on_person_left(session_id):
    """Call this when the perception package reports that the person in front of the
    robot has left. The half-done check-in is dropped; the next person starts fresh."""
    end_session(session_id)

def expire_idle(timeout=None, now=None):
    """End every session silent for longer than SESSION_TIMEOUT_SECONDS. Returns their ids."""
    timeout = config.SESSION_TIMEOUT_SECONDS if timeout is None else timeout
    now = time.time() if now is None else now
    gone = [sid for sid, seen in list(_last_seen.items()) if now - seen > timeout]
    for sid in gone:
        end_session(sid)
    return gone

def is_idle(session_id, timeout=None, now=None):
    timeout = config.SESSION_TIMEOUT_SECONDS if timeout is None else timeout
    seen = _last_seen.get(session_id)
    return seen is not None and ((time.time() if now is None else now) - seen) > timeout

def next_turn(text: str, session_id: str):
    """Send the patient's message. Returns (reply, form, done, department)."""
    _last_seen[session_id] = time.time()
    cfg = {"configurable": {"thread_id": session_id}}
    if app.get_state(cfg).next:                          # graph is paused, waiting for the patient
        out = app.invoke(Command(resume=text), cfg)
    else:                                                # first answer, right after the greeting
        out = app.invoke({"history": [{"role": "bot", "text": greeting()},
                                      {"role": "user", "text": text}],
                          "form": {}, "reply": "", "emergency": False, "failed": False,
                          "outcome": None, "done": False, "department": None, "turns": 0,
                          "session": session_id, "emergency_reason": None, "emergency_source": None,
                          "confirm": None, "confirm_tries": 0, "unclear": 0, "confirmed": None}, cfg)
    if "__interrupt__" in out:                           # still asking
        return out["__interrupt__"][0].value, out["form"], False, None
    if out["done"]:
        _last_seen.pop(session_id, None)                 # finished: nothing left to time out
    return out["reply"], out["form"], out["done"], out["department"]
