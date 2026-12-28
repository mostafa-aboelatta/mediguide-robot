"""Offline tests: the LLM is faked, so no API key or internet is needed.

Run from services/agent:  python -m unittest test_intake -v
"""
import os
os.environ["DEBUG_LOG"] = "0"     # tests never write the real debug log
os.environ["USAGE_LIMITS"] = "0"   # fake requests come hundreds a second: no free-tier counting
import json
import os
import types
import unittest
from unittest import mock

for k in ("GEMINI_API_KEY", "GROQ_API_KEY"):
    os.environ.setdefault(k, "")

import intake
import llm
import prompts
import records
import safety
from robot import Robot

# Keep test alerts and check-ins off the real dashboard: every test writes to a temp folder.
import tempfile
_TMP = tempfile.mkdtemp(prefix="mediguide_test_")
records.LOG_DIR = _TMP
records.EMERGENCIES = os.path.join(_TMP, "emergencies.jsonl")
records.ACKS = os.path.join(_TMP, "emergency_acks.json")
records.CHECKINS = os.path.join(_TMP, "checkins.jsonl")
from llm import config


def fake_chat(forms, department="cardiology", calls=None):
    """Return a fake llm.chat: hands out the scripted forms in order, then a department.
    Every list of messages it receives is appended to `calls`, if given."""
    forms = iter(forms)

    def chat(messages, response_format=None):
        if calls is not None:
            calls.append(messages)
        if response_format["json_schema"]["name"] == "department":   # choose step
            return json.dumps({"department": department})
        return json.dumps(next(forms))                                # extract step
    return chat


def form(complaint="", duration="", severity="", reply="", name="", emergency=False,
         for_other=False, wants_staff=False, leaving=False, department="", guide_to="", asks_departments=False, place_asked=""):
    return {"name": name, "complaint": complaint, "duration": duration, "severity": severity,
            "for_other": for_other, "emergency": emergency, "wants_staff": wants_staff,
            "leaving": leaving, "department": department, "guide_to": guide_to,
            "asks_departments": asks_departments, "place_asked": place_asked, "reply": reply}


def is_confirm(reply):
    return "I'll take you to the" in reply and reply.endswith("okay?")


class IntakeFlow(unittest.TestCase):
    def run_turns(self, chat, messages, auto_yes=True):
        """Send the messages in order. With auto_yes, a confirmation question
        ("... I'll take you to X, okay?") is answered "yes" and the closing is
        recorded in its place; the question itself goes to self.confirms."""
        sid = intake.new_session()
        self.confirms, out = [], []
        with mock.patch.object(llm, "chat", chat):
            for m in messages:
                turn = intake.next_turn(m, sid)
                if auto_yes and not turn[2] and is_confirm(turn[0]):
                    self.confirms.append(turn[0])
                    turn = intake.next_turn("yes", sid)
                out.append(turn)
        return out

    def test_asks_follow_ups_then_picks_department(self):
        chat = fake_chat([
            form("chest tightness", name="Sara", reply="How long has it lasted?"),
            form("chest tightness", "2 days", name="Sara", reply="How bad is it, 1 to 10?"),
            form("chest tightness", "2 days", "7/10", name="Sara", reply="Anything else?"),
        ], department="Cardiology.")
        out = self.run_turns(chat, ["I'm Sara, my chest feels tight", "2 days", "about 7"])
        self.assertEqual(out[0][0], "How long has it lasted?")
        self.assertFalse(out[0][2])
        self.assertIsNone(out[0][1]["duration"])           # empty string became None
        reply, f, done, dep = out[-1]
        self.assertTrue(done)
        self.assertEqual(dep, "cardiology")                # matched despite case and dot
        self.assertEqual(reply, prompts.closing("cardiology", "Sara"))  # no dangling question
        self.assertIn("Cardiology department", reply)

    def test_name_is_asked_before_routing(self):
        calls = []
        chat = fake_chat([
            form("back pain", "a week", "7", reply="May I have your name, please?"),
            form("back pain", "a week", "7", name="Ali"),
        ], department="orthopedics", calls=calls)
        out = self.run_turns(chat, ["my back hurts for a week, about 7", "Ali"])
        self.assertFalse(out[0][2])                         # all medical facts known, but no name yet
        self.assertIn("Still missing: name", calls[1][0]["content"])   # 2nd call: only the name left
        self.assertEqual(out[1][0], prompts.closing("orthopedics", "Ali"))
        self.assertTrue(self.confirms[0].startswith("Nice to meet you, Ali. So, Ali, it's"))
        self.assertTrue(out[1][2])

    def test_name_asked_up_to_three_times_then_declined(self):
        facts = ("back pain", "a week", "7")
        ask = "May I have your name, please?"
        chat = fake_chat([
            form(*facts, reply=ask),                                  # ask 1
            form(*facts, name=prompts.DECLINED, reply="It helps the staff call you. " + ask),  # ask 2
            form(*facts, name=prompts.DECLINED, reply="Could you tell me your name?"),        # ask 3
            form(*facts, name=prompts.DECLINED),                      # 3rd refusal: accepted
        ], department="orthopedics")
        out = self.run_turns(chat, ["back pain for a week, about 7", "I'd rather not say",
                                    "No.", "I said no."])
        for turn in out[:3]:                                      # model gave up early twice: overruled
            self.assertFalse(turn[2])
            self.assertIsNone(turn[1]["name"])
        reply, f, done, dep = out[3]
        self.assertTrue(done)
        self.assertEqual(f["name"], prompts.DECLINED)
        self.assertEqual(reply, prompts.closing("orthopedics"))
        self.assertNotIn(prompts.DECLINED, reply)

    def test_after_three_dodges_chat_continues_without_name(self):
        # Patient never answers the name question and the model never says "declined":
        # after the 3rd ask the code stops asking and the chat goes on normally.
        calls = []
        ask = "May I have your name, please?"
        chat = fake_chat([
            form("cough", reply=ask),
            form("cough", reply=ask),
            form("cough", reply=ask),
            form("cough", reply="How long have you had the cough?"),
            form("cough", "4 days", reply="How bad is it?"),
            form("cough", "4 days", "mild"),
        ], department="internal medicine", calls=calls)
        out = self.run_turns(chat, ["I have a cough", "hmm", "what?", "it's annoying", "4 days", "mild"])
        fourth = calls[3][0]["content"]                           # prompt after the 3rd ask
        self.assertIn("Times you asked for the name: 3 of at most 3", fourth)
        self.assertNotIn("Still missing: name", fourth)
        self.assertIn('name = "declined"', fourth)
        self.assertEqual(out[3][1]["name"], prompts.DECLINED)
        reply, f, done, dep = out[-1]
        self.assertTrue(done)
        self.assertEqual(reply, "Great. Please follow me, I will guide you to the Internal Medicine department.")

    def test_model_giving_up_on_name_early_is_overruled_with_a_new_ask(self):
        # Seen live: after one refusal the model said "staff will help" and asked nothing.
        facts = ("cough", "since Sunday", "moderate")
        chat = fake_chat([
            form(*facts, reply="May I have your name, please?"),
            form(*facts, name=prompts.DECLINED, reply="I understand. Our staff will help you."),
            form(*facts, reply="I understand."),                  # no name, no question
        ])
        out = self.run_turns(chat, ["cough since Sunday, moderate", "I'd rather not say", "no"])
        self.assertEqual(out[1][0], prompts.NAME_ASKS[1])
        self.assertEqual(out[2][0], prompts.NAME_ASKS[2])
        self.assertFalse(out[2][2])

    def test_closing_asks_patient_by_name_to_follow(self):
        self.assertEqual(prompts.closing("cardiology", "Karim"),
                         "Great, Karim. Please follow me, I will guide you to the Cardiology department.")

    def test_closing_for_someone_else_and_spoken_names(self):
        self.assertEqual(prompts.closing("pediatrics", "Adam", for_other=True),
                         "Great. Please follow me with Adam, I will guide you to the Pediatrics department.")
        with mock.patch.dict(config.DEPARTMENT_SPOKEN, {"ent": "Ear, Nose and Throat"}):
            self.assertIn("Ear, Nose and Throat department", prompts.closing("ent", "Hassan"))
            self.assertEqual(prompts.closing("ent", prompts.DECLINED, for_other=True),
                             "Great. Please follow me, I will guide you to the Ear, Nose and Throat department.")

    def test_speaking_for_child_routes_and_closes_with_childs_name(self):
        chat = fake_chat([
            form("fever", "since yesterday", "38.5", for_other=True, reply="May I have your son's name?"),
            form("fever", "since yesterday", "38.5", name="Adam", department="pediatrics"),
        ], department="internal medicine")              # must not be used: department came with the form
        out = self.run_turns(chat, ["my son has a fever since yesterday, 38.5", "Adam"])
        reply, f, done, dep = out[1]
        self.assertEqual(dep, "pediatrics")
        self.assertTrue(f["for_other"])
        self.assertEqual(reply, prompts.closing("pediatrics", "Adam", for_other=True))

    def test_department_picked_in_same_call_saves_a_request(self):
        calls = []
        chat = fake_chat([form("knee pain", "a day", "6", name="Mona", department="orthopedics")], calls=calls)
        _, _, done, dep = self.run_turns(chat, ["knee pain since yesterday, 6, I'm Mona"])[0]
        self.assertEqual((done, dep, len(calls)), (True, "orthopedics", 1))

    def test_invalid_department_in_form_falls_back_to_choose(self):
        calls = []
        chat = fake_chat([form("knee pain", "a day", "6", name="Mona", department="neurology")],
                         department="orthopedics", calls=calls)
        _, _, done, dep = self.run_turns(chat, ["knee pain since yesterday, 6, I'm Mona"])[0]
        self.assertEqual((dep, len(calls)), ("orthopedics", 2))

    def test_real_visit_wanting_the_doctor_starts_a_check_in(self):
        """11 Dec: "Navigate me to the doctor." called a staff member instead of asking what is wrong."""
        chat = fake_chat([form(reply="How may I help you today?"),
                          form(reply="I can only help with check-in. How may I help you today?", wants_staff=True,
                               guide_to="other", place_asked="the doctor"),
                          form("stomach pain", reply="May I have your name, please?")])
        out = self.run_turns(chat, ["want to go to the doctor", "Navigate me to the doctor.", "my stomach hurts"])
        self.assertEqual([o[2] for o in out], [False, False, False])
        self.assertEqual(out[0][0], prompts.EASIER_ASKS["complaint"][0])       # not the greeting's question again
        self.assertEqual(out[1][0], prompts.TO_THE_DOCTOR + prompts.EASIER_ASKS["complaint"][1])
        self.assertIn("name", out[2][0])

    def test_who_wants_a_doctor_and_who_wants_a_person(self):
        for text in ["want to go to the doctor", "I want to talk to a doctor", "Doctor please", "عايز اروح للدكتور"]:
            self.assertTrue(prompts.wants_a_doctor(text), text)
        for text in ["call a doctor", "can a doctor come here", "a doctor, not a robot", "I want a real person"]:
            self.assertFalse(prompts.wants_a_doctor(text), text)
        self.assertTrue(prompts.only_a_doctor("the doctor"))
        self.assertFalse(prompts.only_a_doctor("the eye doctor"))
        self.assertFalse(prompts.only_a_doctor(""))

    def test_the_same_question_is_never_asked_twice_in_a_row(self):
        again = form("knee pain", name="Omar", reply="Omar, how long has your knee been hurting?")
        out = self.run_turns(fake_chat([again, again, again]), ["I'm Omar, my knee hurts", "I don't know", "not sure"])
        self.assertEqual(out[0][0], "Omar, how long has your knee been hurting?")
        self.assertEqual(out[1][0], "Omar, did it start today, a few days ago or longer ago?")
        self.assertEqual(len({o[0] for o in out[:2]}), 2)

    def test_still_no_complaint_after_all_questions_goes_to_staff(self):
        chat = fake_chat([form(reply="What is the problem?")] * 20)
        out = self.run_turns(chat, ["hmm"] * (intake.MAX_QUESTIONS + 1))
        self.assertEqual(out[-1][2:], (True, "staff"))

    def test_wants_staff_hands_over(self):
        chat = fake_chat([form(wants_staff=True, reply="...")])
        reply, _, done, dep = self.run_turns(chat, ["I want to talk to a real person"])[0]
        self.assertEqual((reply, done, dep), (prompts.STAFF_REPLY, True, "staff"))

    def test_leaving_says_goodbye(self):
        chat = fake_chat([form("back pain", reply="How long?"), form("back pain", leaving=True)])
        out = self.run_turns(chat, ["my back hurts", "forget it, I'll come back another day"])
        self.assertEqual(out[1][:4:2] + (out[1][3],), (prompts.LEAVE_REPLY, True, "left"))

    def test_name_is_asked_second(self):
        self.assertEqual(prompts.FIELDS[:2], ["complaint", "name"])
        self.assertIn("for_other", prompts.INTAKE_SCHEMA["json_schema"]["schema"]["required"])
        self.assertEqual(prompts.name_ask(0, for_other=True), "May I have the patient's name, please?")

    def test_friendly_greeting_and_severity_wording(self):
        self.assertTrue(prompts.GREETING.endswith("How may I help you today?"))
        self.assertEqual(prompts.GREETING.count("?"), 1)          # one question, even in the greeting
        self.assertNotIn("what brings you in", prompts.GREETING)
        system = prompts.intake_messages([{"role": "bot", "text": prompts.GREETING}], {}, 0, 8)[0]["content"]
        self.assertIn("1 for low, 2 for medium or 3 for high", system)
        self.assertIn("Nice to meet you, Laila.", system)

    def test_asks_which_departments_gets_the_real_list_and_chat_goes_on(self):
        chat = fake_chat([form(asks_departments=True, reply="I can only help with check-in."),
                          form(guide_to="pediatrics")])
        out = self.run_turns(chat, ["what departments do you have", "pediatrics please"])
        reply, _, done, _ = out[0]
        self.assertFalse(done)
        self.assertEqual(reply, prompts.departments_reply())
        self.assertEqual(reply, "I can take you to Cardiology, Orthopedics, Internal Medicine and Pediatrics. "
                                "Do you need one of them, or is something bothering you today?")
        self.assertEqual(out[1][3], "pediatrics")
        with mock.patch.object(config, "GUIDE_PLACES", ["pharmacy", "reception"]):
            self.assertIn("and Pediatrics, and to the Pharmacy. Do you", prompts.departments_reply())

    def test_two_questions_are_cut_to_one(self):
        chat = fake_chat([form("knee pain", name="Sara",
                               reply="Sorry, Sara. How long has it hurt? And how bad is it?")])
        reply = self.run_turns(chat, ["I'm Sara, my knee hurts"])[0][0]
        self.assertEqual(reply, "Sorry, Sara. How long has it hurt?")
        self.assertEqual(intake.one_question("No question here."), "No question here.")

    def test_a_joke_keeps_its_punchline(self):
        joke = "Why did the robot go to the doctor? It had a virus! What is the problem today?"
        chat = fake_chat([form(reply=joke)])
        self.assertEqual(self.run_turns(chat, ["tell me a joke"])[0][0], joke)
        chat = fake_chat([form(reply="How long has it hurt? And how bad is it?")])
        self.assertEqual(self.run_turns(chat, ["my knee hurts, tell me something funny"])[0][0],
                         "How long has it hurt? And how bad is it?")        # asked for it: nothing cut
        chat = fake_chat([form(reply="How long has it hurt? And how bad is it?")])
        self.assertEqual(self.run_turns(chat, ["my knee hurts"])[0][0], "How long has it hurt?")

    def test_what_brings_you_in_becomes_how_may_i_help(self):
        self.assertEqual(intake.one_question("I can only help with check-in. Could you tell me what brings you in?"),
                         "I can only help with check-in. How may I help you today?")

    def test_every_fixed_line_has_at_most_one_question(self):
        lines = ([prompts.GREETING, prompts.EMERGENCY_REPLY, prompts.STAFF_REPLY, prompts.LEAVE_REPLY,
                  prompts.LLM_DOWN_REPLY, prompts.GUIDE_UNKNOWN_REPLY] + prompts.NAME_ASKS + prompts.NAME_ASKS_OTHER)
        for line in lines:
            self.assertLessEqual(line.count("?"), 1, line)

    def test_closing_greets_when_name_just_given_else_thanks(self):
        f = {"name": "Laila", "complaint": "rash", "duration": "a week", "just_met": True}
        self.assertEqual(prompts.confirm_question("internal medicine", f),
                         "Nice to meet you, Laila. So, Laila, it's rash for a week. "
                         "I'll take you to the Internal Medicine department, okay?")
        self.assertTrue(prompts.closing("internal medicine", "Laila").startswith("Great, Laila."))
        self.assertTrue(prompts.closing("internal medicine", prompts.DECLINED).startswith("Great."))

    def test_name_given_early_is_not_just_met_at_the_end(self):
        chat = fake_chat([form("rash", name="Laila", reply="Nice to meet you, Laila. How long?"),
                          form("rash", "a week", "1", name="Laila", department="internal medicine")])
        out = self.run_turns(chat, ["I'm Laila, I have a rash", "a week, it's a 1"])
        self.assertEqual(out[1][0], prompts.closing("internal medicine", "Laila"))   # "Great, Laila."
        self.assertFalse(self.confirms[0].startswith("Nice to meet you"))     # met at the start, not again

    def test_guide_only_goes_straight_there(self):
        chat = fake_chat([form(guide_to="cardiology", reply="...")])
        reply, f, done, dep = self.run_turns(chat, ["I'm visiting my father in cardiology"])[0]
        self.assertEqual((done, dep), (True, "cardiology"))
        self.assertTrue(f["guide_only"])
        self.assertEqual(reply, "Of course. Please follow me, I will guide you to the Cardiology department.")

    def test_symptoms_make_a_patient_even_if_they_ask_for_a_department(self):
        chat = fake_chat([form("chest feels tight", guide_to="cardiology", reply="Of course."),
                          form("chest feels tight", name="Sami", guide_to="cardiology", reply="Of course."),
                          form("chest feels tight", "two weeks", name="Sami", reply="Sami, how bad is it?")])
        out = self.run_turns(chat, ["My chest feels tight, where is cardiology?", "Sami", "two weeks"])
        self.assertEqual([o[2] for o in out], [False, False, False])           # not walked off without a check-in
        self.assertEqual(out[0][0], prompts.NAME_ASKS[0])
        self.assertEqual(out[1][0], prompts.FACT_ASKS["duration"])

    def test_guide_to_unknown_place_brings_them_back_to_the_check_in(self):
        chat = fake_chat([form(guide_to="other", place_asked="cafeteria", reply="Sure, follow me.")])
        reply, f, done, dep = self.run_turns(chat, ["where is the cafeteria?"])[0]
        self.assertFalse(done)                                   # nobody is walked anywhere
        self.assertIsNone(dep)
        self.assertTrue(reply.startswith(prompts.GUIDE_REDIRECT))
        self.assertTrue(reply.endswith("?"))                    # and the check-in goes on
        self.assertNotIn("follow me", reply)

    def test_a_hospital_tour_is_kindly_turned_into_a_check_in(self):
        # Seen on 2026-12-17: "navigate me through the hospital" got "I will guide you to the reception".
        chat = fake_chat([form(guide_to="reception", place_asked="through the hospital",
                               reply="Sure, I will guide you to the reception.")])
        reply, _, done, dep = self.run_turns(chat, ["can you navigate me through the hospital"])[0]
        self.assertEqual((done, dep), (False, None))
        self.assertTrue(reply.startswith(prompts.AT_RECEPTION_REDIRECT))
        self.assertIn("What is the problem today", reply)
        self.assertNotIn("guide you to the reception", reply)

    def test_redirect_asks_the_next_missing_fact(self):
        chat = fake_chat([form("knee pain", name="Sara", guide_to="other", place_asked="pharmacy", reply="Sure.")])
        reply = self.run_turns(chat, ["my knee hurts, I'm Sara, where's the pharmacy"])[0][0]
        self.assertEqual(reply, prompts.GUIDE_REDIRECT + prompts.FACT_ASKS["duration"])

    def test_the_prompt_never_offers_the_reception_the_robot_stands_at(self):
        system = prompts.intake_messages([{"role": "bot", "text": "hi"}], {}, 0, 8)[0]["content"]
        self.assertIn("also take people to: nothing else.", system)

    def test_names_are_checked_before_saying_not_found(self):
        # The model gave up ("other"), but the hospital has a heart clinic: the code finds it.
        chat = fake_chat([form(guide_to="other", place_asked="heart clinic")])
        reply, f, done, dep = self.run_turns(chat, ["i need to go to the heart clinic"])[0]
        self.assertEqual(dep, "cardiology")
        self.assertEqual(reply, "Of course. Please follow me, I will guide you to the Cardiology department.")

    def test_place_that_is_not_on_the_map_is_never_promised(self):
        for place in ("pharmacy", "lab", "dentist", "eye clinic"):
            chat = fake_chat([form(guide_to="other", place_asked=place)])
            reply, _, done, dep = self.run_turns(chat, [f"where is the {place}?"])[0]
            self.assertEqual((done, dep), (False, None), place)
            self.assertTrue(reply.startswith(prompts.GUIDE_REDIRECT), place)

    def test_a_department_picked_from_the_list_is_walked_to(self):
        # 2026-12-20 live: "Pediatrics please" after the list started a check-in for a child.
        chat = fake_chat([form(asks_departments=True),
                          form(reply="I can certainly take your child to pediatrics. What is the problem today?")])
        out = self.run_turns(chat, ["What departments do you have?", "Pediatrics please"])
        self.assertEqual(out[1][2:], (True, "pediatrics"))
        self.assertTrue(out[1][1]["guide_only"])

    def test_replies_sound_spoken(self):
        self.assertEqual(prompts.contract("I am sorry, I cannot give medical advice. It is fine, you are safe."),
                         "I'm sorry, I can't give medical advice. It's fine, you're safe.")
        self.assertEqual(prompts.contract("Yes, I am."), "Yes, I am.")          # nothing after it: unchanged
        self.assertEqual(prompts.contract("I\u2019m sorry, I can\u2019t."), "I'm sorry, I can't.")   # Groq's quotes
        chat = fake_chat([form(guide_to="other", place_asked="around", reply="Sure, I\u2019ll show you around. Ready?")])
        self.assertTrue(self.run_turns(chat, ["show me around"])[0][0].startswith(prompts.GUIDE_REDIRECT))
        self.assertEqual(prompts.contract("Do not worry, it does not matter."), "Don't worry, it doesn't matter.")
        chat = fake_chat([form(reply="I am a robot. What is the problem today?")])
        self.assertEqual(self.run_turns(chat, ["are you human?"])[0][0], "I'm a robot. What is the problem today?")

    def test_a_kind_answer_to_a_tour_request_is_kept(self):
        nice = ("I'd love to, but I can't give tours. I can take you straight to the right department, "
                "though. Is something bothering you today?")
        chat = fake_chat([form(guide_to="other", place_asked="a tour", reply=nice)])
        reply, _, done, dep = self.run_turns(chat, ["can you give me a tour around the hospital?"])[0]
        self.assertEqual((reply, done, dep), (nice, False, None))

    def test_an_answer_that_promises_a_walk_is_never_kept(self):
        for bad in ("Sure! I'll show you around. Where would you like to start?",
                    "I can't do tours, but follow me to the cafeteria. Hungry?"):
            chat = fake_chat([form(guide_to="other", place_asked="around", reply=bad)])
            reply = self.run_turns(chat, ["show me around"])[0][0]
            self.assertTrue(reply.startswith(prompts.GUIDE_REDIRECT), bad)
        self.assertFalse(prompts.promises_to_walk("I can't give tours, but I can take you to the right department."))
        self.assertFalse(prompts.promises_to_walk("The staff at the reception desk can point the way. "
                                                  "Is something bothering you today?"))

    def test_the_answer_to_their_question_survives_a_repeated_question(self):
        # "What can you do?" right after the greeting: the AI answers and asks "How may I help you
        # today?" again. Only that question is swapped, the answer stays.
        chat = fake_chat([form(reply="I check people in and walk them to the right department. "
                                     "How may I help you today?")])
        reply = self.run_turns(chat, ["what can you do?"])[0][0]
        self.assertEqual(reply, "I check people in and walk them to the right department. "
                                + prompts.EASIER_ASKS["complaint"][0])

    def test_a_swapped_question_does_not_say_the_name_twice(self):
        self.assertEqual(prompts.swap_question("Sorry, Omar. How long has it hurt?",
                                               "Omar, did it start today, a few days ago or longer ago?", "Omar"),
                         "Sorry, Omar. Did it start today, a few days ago or longer ago?")
        self.assertEqual(prompts.swap_question("It helps. May I have your name?", prompts.NAME_ASKS[1]),
                         prompts.NAME_ASKS[1])             # an ask with its own reason replaces it all

    def test_an_answer_without_a_question_gets_the_next_question(self):
        chat = fake_chat([form(reply="I'm a robot, built by a robotics team to help patients here.")])
        reply = self.run_turns(chat, ["are you a human?"])[0][0]
        self.assertTrue(reply.startswith("I'm a robot, built by a robotics team"))
        self.assertTrue(reply.endswith(prompts.EASIER_ASKS["complaint"][0]))

    def test_a_question_during_the_name_ask_is_answered_first(self):
        chat = fake_chat([form("headache", reply="May I have your name, please?"),
                          form("headache", reply="Yes, I'm a robot.")])
        out = self.run_turns(chat, ["I have a headache", "wait, are you a robot?"])
        self.assertEqual(out[1][0], "Yes, I'm a robot. " + prompts.NAME_ASKS[1])
        self.assertTrue(prompts.asked_a_question("are you a robot"))
        self.assertFalse(prompts.asked_a_question("can't say"))
        self.assertFalse(prompts.asked_a_question("no"))

    def test_the_prompt_knows_what_it_can_do_and_stays_honest(self):
        system = prompts.intake_messages([{"role": "bot", "text": prompts.GREETING}], {}, 0, 12)[0]["content"]
        for must in ("You can: check people in", "You can't: give tours", "Never claim or pretend to be human",
                     "Never ignore a question", "- Time now: ", "never say \"follow me\"",
                     "staff at the reception desk", "Privacy: never share anything about other patients"):
            self.assertIn(must, system)
        self.assertRegex(prompts.now_text(__import__("datetime").datetime(2026, 12, 20, 13, 5)),
                         r"^Sunday 20 December 2026, 1:05 PM$")

    def test_aliases_find_the_right_place(self):
        cases = {"the heart clinic please": "cardiology", "where is the bone clinic": "orthopedics",
                 "I'm here to see the GP": "internal medicine", "the children's clinic": "pediatrics",
                 "the front desk": "reception", "where's the cafeteria": None, "take me to the dentist": None}
        for text, want in cases.items():
            self.assertEqual(prompts.match_place(text), want, text)

    def test_model_guide_target_typo_is_rescued(self):
        chat = fake_chat([form(guide_to="peds", place_asked="the kids clinic")])
        _, _, done, dep = self.run_turns(chat, ["where is the kids clinic"])[0]
        self.assertEqual(dep, "pediatrics")

    def test_emergency_beats_guide_only(self):
        chat = fake_chat([form("chest pain", emergency=True, guide_to="cardiology")])
        _, f, done, dep = self.run_turns(chat, ["crushing chest pain, where is cardiology"])[0]
        self.assertEqual(dep, "emergency")
        self.assertFalse(f.get("guide_only"))

    def test_emergency_does_not_wait_for_name(self):
        chat = fake_chat([form("chest", emergency=True)])
        _, f, done, dep = self.run_turns(chat, ["crushing pain in my chest"])[0]
        self.assertEqual((done, dep, f["name"]), (True, "emergency", None))

    def test_emergency_while_waiting_for_name(self):
        chat = fake_chat([
            form("chest discomfort", "an hour", "4", reply="May I have your name, please?"),
            form("chest discomfort", "an hour", "4", emergency=True, reply="May I have your name?"),
        ])
        out = self.run_turns(chat, ["slight chest discomfort for an hour, a 4",
                                    "it's getting much worse and my left arm is numb"])
        reply, f, done, dep = out[1]
        self.assertEqual((reply, done, dep), (prompts.EMERGENCY_REPLY, True, "emergency"))
        self.assertIsNone(f["name"])                        # never asked again

    def test_unknown_department_falls_back(self):
        chat = fake_chat([form("fever", "1 day", "high", name="Mona")], department="Neurology")
        _, _, done, dep = self.run_turns(chat, ["my child has a fever since yesterday, high"])[0]
        self.assertTrue(done)
        self.assertEqual(dep, config.DEFAULT_DEPARTMENT)

    def test_emergency_skips_llm(self):
        def no_llm(*a, **k):
            raise AssertionError("LLM should not be called in an emergency")
        reply, _, done, dep = self.run_turns(no_llm, ["I can't breathe"])[0]
        self.assertEqual((reply, done, dep), (prompts.EMERGENCY_REPLY, True, "emergency"))

    def test_emergency_in_later_answer(self):
        chat = fake_chat([form("bleeding", reply="How long?")])
        out = self.run_turns(chat, ["I cut my hand", "it's severe bleeding"])
        self.assertEqual(out[-1][3], "emergency")

    def test_stops_after_max_questions(self):
        chat = fake_chat([form("pain", reply="Where?")] * (intake.MAX_QUESTIONS + 1))
        out = self.run_turns(chat, ["it hurts"] + ["dunno"] * intake.MAX_QUESTIONS)
        self.assertTrue(out[-1][2])
        self.assertTrue(all(not o[2] for o in out[:-1]))

    def test_robot_greets_first_and_greeting_is_in_context(self):
        self.assertIn(config.ROBOT_NAME, intake.greeting())
        calls = []
        self.run_turns(fake_chat([form(reply="What is wrong?")], calls=calls), ["I'm Sara"])
        msgs = calls[0]
        self.assertEqual(msgs[0]["role"], "system")
        self.assertEqual(msgs[1], {"role": "assistant", "content": intake.greeting()})
        self.assertEqual(msgs[2], {"role": "user", "content": "I'm Sara"})

    def test_every_call_gets_full_conversation_and_known_facts(self):
        # This is what lets a different model take over mid-conversation.
        calls = []
        chat = fake_chat([
            form("knee pain", name="Omar", reply="How long has your knee hurt, Omar?"),
            form("knee pain", "3 days", name="Omar", reply="How bad is it from 1 to 10?"),
            form("knee pain", "3 days", "6", name="Omar"),
        ], department="orthopedics", calls=calls)
        out = self.run_turns(chat, ["I'm Omar, my knee hurts", "3 days", "6"])
        third = calls[2]
        system = third[0]["content"]
        self.assertIn('complaint = "knee pain"', system)
        self.assertIn('duration = "3 days"', system)
        self.assertIn("Still missing: severity", system)
        self.assertIn('name = "Omar"', system)
        self.assertIn("Never introduce yourself", system)
        said = [m["content"] for m in third[1:]]
        self.assertEqual(said, [intake.greeting(), "I'm Omar, my knee hurts",
                                "How long has your knee hurt, Omar?", "3 days",
                                "How bad is it from 1 to 10?", "6"])
        dep_prompt = calls[3][0]["content"]                 # routing sees the conversation too
        self.assertIn("Patient: I'm Omar, my knee hurts", dep_prompt)
        self.assertEqual(out[-1][0], prompts.closing("orthopedics", "Omar"))

    def test_fact_kept_when_new_model_forgets_it(self):
        chat = fake_chat([
            form("headache", "since Monday", reply="How bad is it?"),
            form("headache", "", "", reply="How long?"),     # next model drops duration
        ])
        out = self.run_turns(chat, ["headache since Monday", "hmm"])
        self.assertEqual(out[1][1]["duration"], "since Monday")

    def test_llm_flags_emergency_keywords_miss(self):
        chat = fake_chat([form("face drooping", emergency=True, reply="...")])
        reply, _, done, dep = self.run_turns(chat, ["my dad's face is drooping on one side"])[0]
        self.assertEqual((reply, done, dep), (prompts.EMERGENCY_REPLY, True, "emergency"))

    def test_all_models_down_hands_over_to_staff(self):
        def down(*a, **k):
            raise RuntimeError("All LLM providers failed")
        with mock.patch("sys.stderr"):
            reply, _, done, dep = self.run_turns(down, ["my back hurts"])[0]
        self.assertEqual((reply, done, dep), (prompts.LLM_DOWN_REPLY, True, "reception"))

    def test_departments_come_from_config(self):
        self.assertIs(intake.DEPARTMENTS, config.DEPARTMENTS)
        self.assertEqual(config.DEPARTMENTS, ["cardiology", "orthopedics", "internal medicine", "pediatrics"])
        self.assertEqual(list(config.DEPARTMENT_HINTS), config.DEPARTMENTS)
        self.assertIn(config.DEFAULT_DEPARTMENT, config.DEPARTMENTS)
        self.assertIs(safety.config.EMERGENCY, config.EMERGENCY)


class ProviderFallback(unittest.TestCase):
    def fake_client(self, behaviour):
        def create(**kwargs):
            if isinstance(behaviour, Exception):
                raise behaviour
            msg = types.SimpleNamespace(content=behaviour + ":" + kwargs["model"])
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])
        return types.SimpleNamespace(chat=types.SimpleNamespace(
            completions=types.SimpleNamespace(create=create)))

    def setup_providers(self, main, gemini_key, groq_key, gemini, groq):
        providers = {"gemini": {"key": gemini_key, "models": ["g-model"], "url": "x"},
                     "groq": {"key": groq_key, "models": ["q-model"], "url": "y"}}
        clients = {"gemini": self.fake_client(gemini), "groq": self.fake_client(groq)}
        return [mock.patch.object(config, "PROVIDERS", providers),
                mock.patch.object(config, "LLM_PROVIDER", main),
                mock.patch.object(llm, "_clients", clients)]

    def call(self, *args):
        patches = self.setup_providers(*args)
        for p in patches:
            p.start()
        try:
            return llm.chat([{"role": "user", "content": "hi"}])
        finally:
            for p in patches:
                p.stop()

    def test_gemini_first_by_default(self):
        self.assertEqual(self.call("gemini", "k1", "k2", "gemini", "groq"), "gemini:g-model")

    def test_falls_back_to_groq_on_error(self):
        with mock.patch("sys.stderr"):
            out = self.call("gemini", "k1", "k2", RuntimeError("429 rate limit"), "groq")
        self.assertEqual(out, "groq:q-model")

    def test_groq_can_be_main(self):
        self.assertEqual(self.call("groq", "k1", "k2", "gemini", "groq"), "groq:q-model")

    def test_skips_provider_without_key(self):
        self.assertEqual(self.call("gemini", "", "k2", "gemini", "groq"), "groq:q-model")

    def test_no_keys_gives_clear_error(self):
        with self.assertRaisesRegex(RuntimeError, "No LLM key"):
            self.call("gemini", "", "", "gemini", "groq")

    def test_next_model_tried_when_first_is_retired(self):
        def create(**kwargs):
            if kwargs["model"] == "old":
                raise RuntimeError("404 model retired")
            msg = types.SimpleNamespace(content="ok:" + kwargs["model"])
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])
        client = types.SimpleNamespace(chat=types.SimpleNamespace(
            completions=types.SimpleNamespace(create=create)))
        providers = {"gemini": {"key": "k", "models": ["old", "new"], "url": "x"},
                     "groq": {"key": "", "models": ["q"], "url": "y"}}
        with mock.patch.object(config, "PROVIDERS", providers), \
             mock.patch.object(config, "LLM_PROVIDER", "gemini"), \
             mock.patch.object(llm, "_clients", {"gemini": client}), \
             mock.patch("sys.stderr"):
            self.assertEqual(llm.chat([{"role": "user", "content": "hi"}]), "ok:new")

    def test_all_failing_lists_every_reason(self):
        with mock.patch("sys.stderr"), \
             self.assertRaisesRegex(RuntimeError, "gemini/g-model: busy(.|\\n)*groq/q-model: down"):
            self.call("gemini", "k1", "k2", RuntimeError("busy"), RuntimeError("down"))




KNEE = ("knee pain", "3 days", "2")


class Negation(unittest.TestCase):
    def test_negated_phrases_do_not_trigger(self):
        for text in ["I don't have chest pain now", "no chest pain now", "I am not choking",
                     "I do not have chest pain right now", "never had a seizure... not having a seizure"]:
            self.assertIsNone(safety.emergency_phrase(text), text)

    def test_real_emergencies_still_trigger(self):
        self.assertEqual(safety.emergency_phrase("I can't breathe"), "can't breathe")
        self.assertEqual(safety.emergency_phrase("he is not breathing"), "not breathing")
        self.assertEqual(safety.emergency_phrase("no chest pain now but I can't breathe"), "can't breathe")
        self.assertEqual(safety.emergency_phrase("I have chest pain now"), "chest pain now")

    def test_negated_phrase_goes_on_to_the_model(self):
        chat = fake_chat([form("checkup", reply="May I have your name, please?")])
        sid = intake.new_session()
        with mock.patch.object(llm, "chat", chat):
            reply, f, done, dep = intake.next_turn("I don't have chest pain now, just a checkup", sid)
        self.assertFalse(done)


class Records(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.patches = [mock.patch.object(records, "LOG_DIR", d),
                        mock.patch.object(records, "EMERGENCIES", os.path.join(d, "emergencies.jsonl")),
                        mock.patch.object(records, "ACKS", os.path.join(d, "emergency_acks.json")),
                        mock.patch.object(records, "CHECKINS", os.path.join(d, "checkins.jsonl"))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_keyword_emergency_alerts_staff_with_reason(self):
        chat = fake_chat([])
        sid = intake.new_session()
        with mock.patch.object(llm, "chat", chat), mock.patch("builtins.print"):
            reply, f, done, dep = intake.next_turn("my husband is not breathing", sid)
        self.assertEqual((done, dep, reply), (True, "emergency", prompts.EMERGENCY_REPLY))
        [alert] = records.emergencies()
        self.assertEqual((alert["reason"], alert["source"], alert["session"]),
                         ('Said "not breathing"', "keyword", sid))
        self.assertEqual(alert["patient_said"], "my husband is not breathing")
        self.assertIsNone(alert["acknowledged"])
        self.assertIsNone(records.acknowledgement(sid))            # the robot is still waiting
        self.assertEqual(records.acknowledge(alert["id"], by="Mona")["by"], "Mona")
        self.assertEqual(records.acknowledge(alert["id"], by="Sara")["by"], "Mona")   # the first nurse keeps the patient
        self.assertEqual(records.emergencies()[0]["acknowledged"]["by"], "Mona")
        self.assertEqual(records.acknowledgement(sid)["by"], "Mona")
        self.assertEqual(prompts.nurse_title("Mona"), "Nurse Mona")
        self.assertEqual(prompts.nurse_title("Dr. Ali"), "Dr. Ali")

    def test_ai_emergency_alert_carries_the_models_reason(self):
        f = form("headache", emergency=True)
        f["emergency_reason"] = "Sudden worst headache of life"
        sid = intake.new_session()
        with mock.patch.object(llm, "chat", fake_chat([f])), mock.patch("builtins.print"):
            intake.next_turn("worst headache of my life, it came suddenly", sid)
        [alert] = records.emergencies()
        self.assertEqual((alert["reason"], alert["source"]), ("Sudden worst headache of life", "ai"))
        self.assertEqual(alert["facts"], {"complaint": "headache"})

    def test_everything_older_than_24h_is_deleted(self):
        import time
        old = os.path.join(records.LOG_DIR, "old_chat.txt")
        new = os.path.join(records.LOG_DIR, "new_chat.txt")
        running = os.path.join(records.LOG_DIR, "x_running.txt")
        for path in (old, new, running):
            open(path, "w").close()
        day_ago = time.time() - 25 * 3600
        os.utime(old, (day_ago, day_ago))
        os.utime(running, (day_ago, day_ago))
        with mock.patch("builtins.print"):
            with mock.patch.object(records, "_now", lambda: day_ago):
                old_alert = records.raise_emergency("s1", "old", "keyword", "x", {}, [])
                records.add_checkin("s1", "cardiology", "old one", {})
            records.raise_emergency("s2", "new", "keyword", "y", {}, [])
            records.add_checkin("s2", "cardiology", "new one", {})
        records.acknowledge(old_alert["id"])
        records.purge_old()
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(new))
        self.assertTrue(os.path.exists(running))       # a chat still going is never deleted
        self.assertEqual([a["reason"] for a in records._read_jsonl(records.EMERGENCIES)], ["new"])
        self.assertEqual([c["summary"] for c in records.checkins()], ["new one"])
        with open(records.ACKS) as fh:
            self.assertEqual(json.load(fh), {})


class Confirm(unittest.TestCase):
    def start(self, forms, department="orthopedics"):
        self.sid = intake.new_session()
        self.patch = mock.patch.object(llm, "chat", fake_chat(forms, department))
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def say(self, text):
        return intake.next_turn(text, self.sid)

    def test_robot_confirms_before_guiding(self):
        self.start([form(*KNEE, name="Omar", department="orthopedics")])
        reply, f, done, dep = self.say("I'm Omar, knee pain for 3 days, it's a 2")
        self.assertFalse(done)
        self.assertEqual(reply, "Nice to meet you, Omar. So, Omar, it's knee pain for 3 days. "
                                "I'll take you to the Orthopedics department, okay?")
        reply, f, done, dep = self.say("Yes, please")
        self.assertEqual((done, dep), (True, "orthopedics"))
        self.assertEqual(reply, prompts.closing("orthopedics", "Omar"))

    def test_model_short_summary_is_used(self):
        f = form(*KNEE, name="Omar", department="orthopedics")
        f["short_summary"] = "left knee pain for 3 days"
        self.start([f])
        reply = self.say("knee")[0]
        self.assertIn("it's left knee pain for 3 days.", reply)
        self.assertEqual(prompts._summary_phrase({"short_summary": "a rash on my arm"}), "a rash on your arm")

    def test_correction_is_read_again_and_reconfirmed(self):
        self.start([form(*KNEE, name="Omar", department="orthopedics"),
                    form("ankle pain", "3 weeks", "2", name="Omar", department="orthopedics")])
        self.say("I'm Omar, knee pain for 3 days, it's a 2")
        reply, f, done, dep = self.say("No, it's my ankle, and it's been 3 weeks")
        self.assertFalse(done)
        self.assertIn("ankle pain for 3 weeks", reply)
        self.assertTrue(is_confirm(reply))
        self.assertEqual(self.say("yes")[2:], (True, "orthopedics"))

    def test_plain_no_asks_what_was_wrong(self):
        self.start([form(*KNEE, name="Omar", department="orthopedics"),
                    form("knee pain", "3 months", "2", name="Omar", department="orthopedics")])
        self.say("I'm Omar, knee pain for 3 days, it's a 2")
        reply, f, done, dep = self.say("no")
        self.assertEqual((reply, done), ("Sorry about that, Omar. What did I get wrong?", False))
        reply = self.say("it's 3 months, not 3 days")[0]
        self.assertIn("knee pain for 3 months", reply)

    def test_two_wrong_summaries_hand_over_to_staff(self):
        self.start([form(*KNEE, name="Omar", department="orthopedics"),
                    form("ankle pain", "3 days", "2", name="Omar", department="orthopedics")])
        self.say("I'm Omar, knee pain for 3 days, it's a 2")
        self.say("No, it's my ankle")
        reply, f, done, dep = self.say("no, that's still wrong")
        self.assertEqual((reply, done, dep), (prompts.CONFIRM_GIVE_UP, True, "staff"))

    SAME = form(*KNEE, name="Mostafa", department="orthopedics")

    def test_real_visit_that_got_stuck(self):
        """11 Dec: "ليه؟" then "اوكي" three times; the robot repeated the same question every time."""
        self.start([self.SAME, self.SAME])
        first = self.say("Mostafa, knee pain for 3 days, it's a 2")[0]
        second, f, done, dep = self.say("ليه؟")
        self.assertFalse(done)
        self.assertEqual(second, prompts.confirm_again("orthopedics"))
        self.assertNotEqual(first, second)
        self.assertEqual(self.say("اوكي. اوكي.")[2:], (True, "orthopedics"))

    def test_a_no_that_changes_nothing_is_not_answered_with_the_same_question(self):
        self.start([self.SAME, self.SAME])
        self.say("Mostafa, knee pain for 3 days, it's a 2")
        self.assertEqual(self.say("I have no other symptoms")[0], prompts.confirm_again("orthopedics"))

    def test_the_ai_understands_a_yes_the_word_list_does_not_know(self):
        self.start([self.SAME, dict(self.SAME, agrees=True)])
        self.say("Mostafa, knee pain for 3 days, it's a 2")
        reply, f, done, dep = self.say("vamos")
        self.assertEqual((reply, done, dep), (prompts.closing("orthopedics", "Mostafa"), True, "orthopedics"))

    def test_agreeing_only_counts_for_the_okay_question(self):
        self.start([dict(form("knee pain", reply="May I have your name, please?"), agrees=True)])
        self.assertFalse(self.say("my knee hurts")[2])

    def test_unclear_answers_never_get_the_same_question_twice(self):
        self.start([self.SAME] * 4)
        asked = [self.say("Mostafa, knee pain for 3 days, it's a 2")[0]] + [self.say("0")[0] for _ in range(2)]
        self.assertEqual(asked[1:], [prompts.confirm_again("orthopedics"),
                                     prompts.confirm_again("orthopedics", prompts.confirm_again("orthopedics"))])
        self.assertEqual(len(set(asked)), 3)

    def test_a_number_is_not_a_name(self):
        self.start([form("stomach pain", "since yesterday", "7", name="7", reply="Nice to meet you, 7.")])
        reply, f, done, dep = self.say("7")
        self.assertEqual((reply, f["name"], done), (prompts.name_ask(0), None, False))      # the first time it asks
        self.assertTrue(prompts.looks_like_a_name("Karim") and prompts.looks_like_a_name("كريم"))
        self.assertFalse(prompts.looks_like_a_name("38.5"))

    def test_answers_that_stay_unclear_go_to_staff(self):
        self.start([self.SAME] * 6)
        self.say("Mostafa, knee pain for 3 days, it's a 2")
        replies = [self.say("hmm") for _ in range(prompts.UNCLEAR_TRIES)]
        self.assertEqual([r[2] for r in replies], [False, False, True])
        self.assertEqual((replies[-1][0], replies[-1][3]), (prompts.CONFIRM_GIVE_UP, "staff"))

    def test_a_correction_without_the_word_no_gets_the_new_summary(self):
        self.start([self.SAME, form("knee pain", "3 weeks", "2", name="Mostafa", department="orthopedics")])
        self.say("Mostafa, knee pain for 3 days, it's a 2")
        self.assertIn("knee pain for 3 weeks", self.say("it has been three weeks")[0])

    def test_emergency_instead_of_yes_or_no(self):
        self.start([self.SAME, dict(self.SAME, emergency=True, agrees=True)])
        self.say("Mostafa, knee pain for 3 days, it's a 2")
        with mock.patch.object(records, "raise_emergency") as alert:
            self.assertEqual(self.say("everything is turning black")[2:], (True, "emergency"))
        alert.assert_called_once()

    def test_emergency_during_confirmation(self):
        self.start([form(*KNEE, name="Omar", department="orthopedics")])
        self.say("I'm Omar, knee pain for 3 days, it's a 2")
        with mock.patch.object(records, "raise_emergency") as alert:
            reply, f, done, dep = self.say("yes but now I can't breathe")
        self.assertEqual((done, dep), (True, "emergency"))
        alert.assert_called_once()

    def test_confirm_answer_words(self):
        for text in ["yes", "Yeah sure", "okay", "that's right", "aywa", "تمام", "اوكي. اوكي.", "أوكي", "أيوة", "يس", "aoki"]:
            self.assertEqual(prompts.confirm_answer(text), "yes", text)
        for text in ["no", "No, it's my ankle", "that's not right", "yes but actually 3 weeks", "لأ", "لا شكرا"]:
            self.assertEqual(prompts.confirm_answer(text), "no", text)
        self.assertEqual(prompts.confirm_answer("hmm"), "unclear")
        self.assertTrue(prompts.is_plain_no("No."))
        self.assertFalse(prompts.is_plain_no("No, it's my ankle"))


class Sessions(unittest.TestCase):
    def test_person_left_resets_the_check_in(self):
        sid = intake.new_session()
        cfg = {"configurable": {"thread_id": sid}}
        with mock.patch.object(llm, "chat", fake_chat([form("cough", reply="May I have your name?")])):
            intake.next_turn("I have a cough", sid)
        self.assertTrue(intake.app.get_state(cfg).next)        # waiting for the patient
        intake.on_person_left(sid)
        self.assertFalse(intake.app.get_state(cfg).next)       # forgotten
        self.assertNotIn(sid, intake._last_seen)

    def test_idle_sessions_expire(self):
        import time
        sid = intake.new_session()
        with mock.patch.object(llm, "chat", fake_chat([form("cough", reply="May I have your name?")])):
            intake.next_turn("I have a cough", sid)
        now = time.time()
        self.assertFalse(intake.is_idle(sid, now=now))
        later = now + config.SESSION_TIMEOUT_SECONDS + 1
        self.assertTrue(intake.is_idle(sid, now=later))
        self.assertIn(sid, intake.expire_idle(now=later))
        self.assertFalse(intake.app.get_state({"configurable": {"thread_id": sid}}).next)


class Arrival(unittest.TestCase):
    def test_summary_spoken_at_the_department(self):
        f = {"name": "Omar", "complaint": "knee pain", "duration": "3 days", "severity": "2 (medium)"}
        self.assertEqual(prompts.arrival_summary("orthopedics", f, "10:42"),
                         "Hello. This is Omar. Reason for visit: knee pain. Duration: 3 days. "
                         "Severity: 2 (medium). Checked in by MediGuide at 10:42.")
        anon = prompts.arrival_summary("orthopedics", {"name": "declined", "complaint": "checkup",
                                                       "duration": "no symptoms"}, "09:00")
        self.assertTrue(anon.startswith("Hello. I've brought a patient. Reason for visit: checkup."))
        self.assertNotIn("Duration", anon)

    def test_robot_guides_speaks_then_goes_home(self):
        events = []
        bot = Robot(say=lambda t: events.append(("say", t)), go_to=lambda p: events.append(("go", p)))
        bot.guide("orthopedics", "Hello. This is Omar.")
        bot.guide("pharmacy")
        self.assertEqual(events, [("go", "orthopedics"), ("say", "Hello. This is Omar."), ("go", "reception"),
                                  ("go", "pharmacy"), ("say", "Here we are, this is the Pharmacy."),
                                  ("go", "reception")])

if __name__ == "__main__":
    unittest.main()
