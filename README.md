# MediGuide: a hospital reception robot

[![tests](https://github.com/mostafa-aboelatta/mediguide-robot/actions/workflows/tests.yml/badge.svg)](https://github.com/mostafa-aboelatta/mediguide-robot/actions/workflows/tests.yml)
[![licence: AGPL-3.0](https://img.shields.io/badge/licence-AGPL--3.0-blue)](LICENSE)

MediGuide notices a person who is waiting, talks with them by voice, chooses the right department, and
drives them there. In an emergency it calls a nurse at once.

## Watch the videos

[![Three videos: one full visit, a second visit through a real door, and an emergency](docs/images/videos.png)](https://www.youtube.com/playlist?list=PLIlLVFfwQkxo)

**[Watch all three on YouTube](https://www.youtube.com/playlist?list=PLIlLVFfwQkxo)**, with sound: one full visit (1:32), a second visit through a door
(1:42) and an emergency (0:41).

## The problem

A new visitor in a hospital often does not know which department they need, or how to get there. Reception
is busy, and an urgent case can wait in the same line as everybody else. We wanted to see how much of that
first contact a small robot can do.

## How a visit works

| | Step | What happens |
|---|---|---|
| 1 | **Notice** | The camera sees a person standing close for 3 seconds, and the robot greets them |
| 2 | **Ask** | One question at a time: the problem, the name, since when, how bad |
| 3 | **Choose** | Cardiology, Orthopedics, Internal Medicine or Pediatrics |
| 4 | **Confirm** | "So it's knee pain for a week. I'll take you to Orthopedics, okay?" |
| 5 | **Guide** | "Please follow me." It drives there by itself, on its map |
| 6 | **Return** | It says where they are, and drives back to reception |

**In an emergency** ("I can't breathe") it stops asking questions. The nurses' page turns red and beeps, a
nurse accepts, and the robot tells the patient who is coming.

| The face: the patient sees and hears this | The nurses' page: an emergency |
|---|---|
| ![Robot face asking how long the knee has been hurting](docs/images/face-checkin.png) | ![Red alarm on the nurses' page, waiting for a nurse to accept](docs/images/nurses-alarm.png) |

*All patients and nurses in these pictures are invented.*

## How it is built

Read it from left to right. It is one visit, in five steps.

![One visit in five steps: see, talk, check for danger, choose the department, drive. Danger sends an alarm to the nurses at once.](docs/images/how-it-works.svg)

**The main idea: the AI suggests, normal code decides.** An AI model understands what the person says. But
normal code checks every answer: one question at a time, no question twice in a row, and only places that are
really on the robot's map.

| Part | What we used |
|---|---|
| Conversation | Python 3.11, LangGraph, 8 AI models in a backup line (Gemini, Gemma, gpt-oss) |
| Voice | Speech to text with voice detection, gTTS for speaking |
| Vision | YOLOv8 nano, run through OpenCV on the robot |
| Driving | ROS 1 Melodic: `gmapping`, `amcl`, `move_base`, EKF |
| Computer | NVIDIA Jetson Nano, 4 GB |
| Sensors | YDLIDAR T-mini Plus, BNO085 direction sensor, Logitech C270 camera |
| Motors | REV Expansion Hub, 2 HD Hex motors |

More: [how it works](docs/architecture.md), [hardware and photos](docs/hardware.md),
[what we chose and why](docs/decisions.md)

## Free AI plans have limits. The patient does not have to start again

A free plan allows only so many requests per minute, tokens per minute and requests per day. Then the AI refuses, and a
patient would be left waiting in the middle of a conversation.

**The program counts its own use, leaves a model before it is full, and continues with the next one. The patient does
not have to start again.**

![The whole conversation goes to the first model that still has space. Model 1 is almost full and is skipped, model 2 answers, models 3 to 8 wait in line.](docs/images/free-ai-limits.svg)

- **It leaves early:** just before a limit, not after a refusal. A refusal costs time.
- **It remembers:** the counts are saved, so a restart does not forget them.
- **It has a plan B:** if a model still refuses, it rests as long as the refusal says. The last model in line is from
  another company.

### How it counts requests and tokens

**Requests:** every question sent to a model counts as one, even if the model refuses it.

**Tokens** are small pieces of text, about 4 characters each. They are counted in two steps:

1. **Before sending, an estimate:** characters ÷ 4, plus 400 for the answer. For example, 8,000 characters are about
   2,400 tokens. This shows if the model still has space for the question.
2. **After the answer, the real number:** the AI service reports how many tokens it used, and the program saves that. If
   there is no number, or the request failed, the estimate stays.

For speech to text there is only an estimate: about 32 tokens for each second of sound, plus 200.

Before every question, three limits are checked. For the first model in line, `gemini-3.1-flash-lite`:

| Limit | Free plan (December 2026) | The model is skipped |
|---|---|---|
| Requests per minute | 15 | after 14 |
| Tokens per minute | 250,000 | if this question would go over 225,000 (90%) |
| Requests per day | 500 | after 498 |

The program sees only its own requests. If something else uses the same key, a refusal can still happen, and then the
next model answers.

The code: [`usage.py`](code/services/agent/usage.py) counts, and [`llm.py`](code/services/agent/llm.py) chooses the model.

## Results

| | Result |
|---|---|
| **Waiting for an answer**, from the patient's last word to the robot's voice | 8.3 seconds on average. More than half came in under 7.5 seconds |
| **One visit**, from "hello" to arriving at the department | 2 minutes 43 seconds on average |
| **Errors in listening**, when the patient had to say it again | 4 of 27 answers (15%) |

Measured in the videos of 5 visits with the real robot, on 20 and 21 December 2026, while other people were talking in
the room. One of the 5 drives did not finish, so the visit time is the average of the other 4.
[How we measured it](docs/testing.md#measured-in-the-videos)

## Try it without the robot

You need Python 3.11 and a free Gemini key from <https://aistudio.google.com/apikey>.

```powershell
git clone https://github.com/mostafa-aboelatta/mediguide-robot
cd mediguide-robot/code
python -m pip install -r services/agent/requirements.txt
copy .env.example .env          # then put your key in .env (macOS and Linux: cp)
cd services/agent
python chat.py                  # talk to MediGuide by typing
```

The drives are pretend until you give it a robot's address. The tests need no key:
[docs/testing.md](docs/testing.md). The web pages and the robot: [docs/setup.md](docs/setup.md).

## What is in this repository

```
code/assistant/            settings: departments, emergency phrases, AI models, voice
code/services/agent/       conversation, voice, face page, visits, tests
code/services/dashboard/   the nurses' page
code/ros_ws/               the person detector
code/robot/                scripts to install, start and stop it on the Jetson
code/usb_ports/            finds each USB device by what it says, so any cable fits any port
docs/                      how it works, decisions, problems, tests, set-up, privacy
CREDITS.md                 who made what, and software from others
```

The ROS navigation package and the control page are not included here. MediGuide sends them simple web requests,
such as "go to this room".

## Team

A prototype built by a team of five: **Seif Soliman, Jaida Sherif, Malak Bokl, Mustafa Aboelatta** and
**Karim Magdy**.

Supervised by **Eng. Kareem Yousri**.

## Limits

- This is a prototype. It has not been tested with real patients.
- It speaks and understands English only.
- It needs internet, because hearing, language and voice use cloud services.
- The lidar sees one flat plane. It misses things above and below it.

## Licence

[AGPL-3.0](LICENSE). The person detector uses [Ultralytics YOLOv8](https://github.com/ultralytics/ultralytics), which
has the same licence. If you share a changed version, or let people use it over a network, you must share your
code too. The package `code/ros_ws/src/person_waiting` is marked MIT by its author.
