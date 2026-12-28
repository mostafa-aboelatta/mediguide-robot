import os

try:                      # optional: read keys from a local .env file (gitignored)
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), '.env'))
except ImportError:
    pass

KEY = os.environ.get('GOOGLE_API_KEY', '')   # Google speech-to-text / text-to-speech (on the Jetson)

# ---- LLM providers (both have a free tier, both speak the OpenAI API) ----
# LLM_PROVIDER picks the main one; the other is used as a fallback if its key is set.
LLM_PROVIDER = os.environ.get('LLM_PROVIDER', 'gemini').lower()

GEMINI_KEY = os.environ.get('GEMINI_API_KEY', '')      # free key from aistudio.google.com
# Comma-separated: the next model is tried if one hits its limit (429), is busy (503)
# or is gone (404). Order follows the AI Studio free-tier limits (checked 2026-12-05):
#   gemini-3.1-flash-lite   15 req/min, 500 req/day  (first: ~1.5 s a reply in the latency log)
#   gemini-3.5-flash-lite   15 req/min, 500 req/day  (second: 4-8 s a reply and some 503s, 2026-12-16)
#   gemma-4-26b-a4b-it      30 req/min, ~14.4K req/day, but only 16K tokens/min
#   gemma-4-31b-it          30 req/min, ~14.4K req/day, but only 16K tokens/min
#   last resort, only when all of the above are full or failing (5 req/min, only 20 a day each;
#   about 4-5 s a reply, timed with the real check-in prompt on 2026-12-20):
#   gemini-robotics-er-2-preview 4.0 s, gemini-3-flash-preview 4.3 s, gemini-helium 4.7 s
# Too slow for the 6 s the robot gives a model (2026-12-20): gemini-3.6-flash 10 s, gemini-4-hydrogen 20 s+.
# gemini-3.8-flash (5 req/min, only 20 a day) was dropped on 2026-12-19: it was used up by midday and
# only cost a failed try. Groq (GROQ_API_KEY) is the very last backup: another company, its own limits.
# One patient takes about 3-7 requests. Retired for new keys (404): gemini-2.5-flash, gemini-2.5-flash-lite.
GEMINI_MODEL = os.environ.get('GEMINI_MODEL', 'gemini-3.1-flash-lite,gemini-3.5-flash-lite,'
                              'gemma-4-26b-a4b-it,gemma-4-31b-it,'
                              'gemini-robotics-er-2-preview,gemini-3-flash-preview,gemini-helium')

# Free-tier limits per model: (requests per minute, tokens per minute, requests per day), from the
# AI Studio dashboard on 2026-12-18 (aistudio.google.com/rate-limit). They are counted per Google
# project, and the daily ones reset at midnight Pacific time. usage.py keeps MediGuide just under them,
# so it moves to the next model before Google refuses. A model not listed here is never skipped.
MODEL_LIMITS = {
    'gemini-3.1-flash-lite': (15, 250_000, 500),
    'gemini-3.5-flash-lite': (15, 250_000, 500),
    'gemma-4-26b-a4b-it':    (30, 16_000, 14_400),
    'gemma-4-31b-it':        (30, 16_000, 14_400),
    'gemini-robotics-er-2-preview': (5, 250_000, 20),
    'gemini-3-flash-preview':       (5, 250_000, 20),
    'gemini-helium':                (5, 250_000, 20),
    'gemini-3.8-flash':      (5, 250_000, 20),
    'gemini-transcribe-1':   (30, 100_000, 300),       # hearing (listen.py)
}
GEMINI_URL = 'https://generativelanguage.googleapis.com/v1beta/openai/'

GROQ_KEY = os.environ.get('GROQ_API_KEY', '')          # free key from console.groq.com
GROQ_MODEL = os.environ.get('GROQ_MODEL', 'openai/gpt-oss-20b')
GROQ_URL = 'https://api.groq.com/openai/v1'

PROVIDERS = {
    'gemini': {'key': GEMINI_KEY, 'models': [m.strip() for m in GEMINI_MODEL.split(',') if m.strip()], 'url': GEMINI_URL},
    'groq':   {'key': GROQ_KEY,   'models': [m.strip() for m in GROQ_MODEL.split(',') if m.strip()],   'url': GROQ_URL},
}

MIC = 'plughw:2,0'       # from "arecord -l": card 2, device 0
SPEAKER = 'plughw:1,0'   # from "aplay -l"

# Departments the robot can guide to: the 4 rooms on the robot's map. On the robot's page the
# rooms must be named Cardiology, Orthopedics, Internal Medicine and Pediatrics (at most 24 letters).
# Check with: python services/agent/navigation.py
DEPARTMENTS = ['cardiology', 'orthopedics', 'internal medicine', 'pediatrics']
DEFAULT_DEPARTMENT = 'internal medicine'                          # used when the LLM answer doesn't match
# What each department takes; helps the LLM pick. Keep in step with DEPARTMENTS.
DEPARTMENT_HINTS = {
    'cardiology': 'heart: chest pain or tightness that is not an emergency, palpitations, racing or '
                  'irregular heartbeat, high blood pressure, heart check-ups',
    'orthopedics': 'bones, joints, muscles and back: sprains, twisted ankles, fractures that are not an '
                   'emergency, joint, knee, shoulder or back pain, sports injuries, falls',
    'internal medicine': 'the general clinic for adults: fever, flu, infections, stomach pain, diarrhea, '
                         'vomiting, headache, dizziness, tiredness, diabetes, urinary problems, and every '
                         'problem no other department here takes (skin, ear, nose, throat, eyes, teeth, '
                         'pregnancy and women\'s health, lumps, small wounds)',
    'pediatrics': 'any patient under 16 (child, baby, son, daughter), whatever the problem',
}
# How the robot says a department out loud, if not simply its name in Title Case.
DEPARTMENT_SPOKEN = {}

# Other places inside the hospital the robot can guide to (not check-in departments).
# Only add a place that is also a named room on the robot's map.
GUIDE_PLACES = ['reception']

# Other words people use for a department or place. Matched before the robot says
# "I can't guide you there", so "the heart clinic" still finds the right room.
PLACE_ALIASES = {
    'cardiology': ['heart clinic', 'heart department', 'cardiologist'],
    'orthopedics': ['orthopaedics', 'orthopedic', 'bone clinic', 'bones department'],
    'internal medicine': ['internal', 'general medicine', 'general practitioner', 'gp'],
    'pediatrics': ['paediatrics', 'pediatric', 'children clinic', "children's clinic", 'kids clinic', 'pediatrician'],
    'reception': ['front desk', 'information desk', 'help desk'],
}

ROBOT_NAME = 'MediGuide'
# Fast path: these phrases call a nurse at once, without waiting for the LLM (and even if it is down).
# Only unambiguous, happening-now phrases: "my father had a stroke last year" must not match.
# Everything else (stroke signs, chest pain with red flags, ...) is judged by the LLM.
EMERGENCY = ['chest pain now', 'chest pain right now', 'cannot breathe', "can't breathe",
             'cant breathe', 'bleeding a lot', 'severe bleeding', 'unconscious', 'not breathing',
             'choking', 'overdose', 'kill myself', 'want to die', 'suicide', 'water broke',
             'having a seizure', "can't wake", 'cannot wake']
# Words that cancel an emergency phrase when they come just before it in the same part of
# the sentence: "I don't have chest pain now" is not an emergency, "I can't breathe" is.
NEGATIONS = ['no', 'not', "don't", 'dont', 'do not', "doesn't", 'does not', "didn't", 'did not',
             'never', 'without', "isn't", "wasn't", "haven't", "hasn't", 'no longer', 'not anymore']

NURSE_WORDS = ['nurse']

# Records, alerts and the staff dashboard (all local, nothing leaves this computer).
LOG_RETENTION_HOURS = 24          # chat logs, check-in summaries and emergency alerts are deleted after this
EMERGENCY_WAIT_SECONDS = 30      # after an emergency the robot waits at most this long for a nurse to accept it on the
                                 # nurses' station, then tells the patient and is free for the next one
SESSION_TIMEOUT_SECONDS = 90      # silence after which the check-in resets (the patient walked away)
NO_ANSWER_SECONDS = 30            # the same, for someone who never answered the greeting at all
# The nurses' station page (services/dashboard/server.py). 127.0.0.1: only this computer can open it;
# on the robot start.sh sets 0.0.0.0, so the nurses' computers on the robot's Wi-Fi can.
DASHBOARD_HOST = os.environ.get('DASHBOARD_HOST', '127.0.0.1').strip() or '127.0.0.1'
DASHBOARD_PORT = int(os.environ.get('DASHBOARD_PORT', '8765'))
# The nurses who may accept an emergency, with their (hashed) passwords: services/dashboard/nurses.py
NURSES_FILE = os.environ.get('NURSES_FILE') or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'nurses.json')
HOME = 'reception'                # where the robot waits between patients (the robot's own name for it is "home")

# ---- Navigation (services/agent/navigation.py) ----
# The robot's web page, e.g. http://<robot>:8080 . Empty = drives are only simulated.
ROBOT_URL = os.environ.get('ROBOT_URL', '').strip()
NAV_TIMEOUT_SECONDS = 300         # give up on a drive after this (0.2 m/s: about 60 m)
# Departments are found by the room names on the robot's page. Only needed to point one at
# another room, e.g. {'pediatrics': 'room4'}.
NAV_ROOMS = {}

# ---- Voice (services/agent/speech.py speaks, listen.py listens). Typing always works too. ----
SPEAK = os.environ.get('SPEAK', '1') != '0'            # 0: the robot does not talk
LISTEN = os.environ.get('LISTEN', '1') != '0'          # 0: the microphone stays off
VOICE = os.environ.get('VOICE', 'google').strip().lower()      # google, gemini or offline
VOICE_LANGUAGE = 'en-US'                               # the robot answers in English
MIN_CONFIDENCE = float(os.environ.get('MIN_CONFIDENCE', '0.5'))  # English only: ignore what Google is less sure of
MIC_NAME = os.environ.get('MIC_NAME', '').strip()      # part of the microphone's name; empty = the default one
GEMINI_STT_MODEL = os.environ.get('GEMINI_STT_MODEL', 'gemini-transcribe-1')         # speech to text
GEMINI_TTS_MODEL = os.environ.get('GEMINI_TTS_MODEL', 'gemini-3.8-flash-lite-tts')   # text to speech, VOICE=gemini
GEMINI_VOICE = 'Kore'
GEMINI_AUDIO_URL = 'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent'
# ---- On the robot (services/agent/mediguide_robot.py; robot/start.sh sets these) ----
# The robot has no screen or speaker yet: a web page shows the chat and plays the voice.
SPEAKER = os.environ.get('SPEAKER', 'local').strip().lower()    # local: this computer's speaker; web: the page
MICROPHONE = os.environ.get('MICROPHONE', 'local').strip().lower()  # local: this computer's microphone; web: the page's
SCREEN_PORT = int(os.environ.get('SCREEN_PORT', '8090'))        # the page: http://<robot>:8090/
CAMERA = os.environ.get('CAMERA', '0').strip()                  # camera number, a video file, or off
PERSON_MODEL = os.environ.get('PERSON_MODEL', '').strip()       # .onnx (OpenCV) or .pt (PyTorch); empty = yolov8n.pt
CAMERA_EVERY = float(os.environ.get('CAMERA_EVERY', '0.4'))     # seconds between two looks for a patient

# Hints for the speech recognition: short words it gets wrong with an accent ("okay" became "aoki").
# No "low" here: an Arabic "la" (no) was then heard as "low".
PHRASES = ['yes', 'yeah', 'okay', 'no'] + [d.title() for d in DEPARTMENTS]
