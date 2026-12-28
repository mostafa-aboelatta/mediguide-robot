# How MediGuide works

## The big picture

The robot's own computer (a Jetson Nano) runs everything except the heavy AI. Hearing, language and voice
use cloud services, because the Jetson is too small for them.

Read it from left to right. It is one visit, in five steps.

![One visit in five steps: see, talk, check for danger, choose the department, drive. Danger sends an alarm to the nurses at once.](images/how-it-works.svg)

## One visit, step by step

| Stage | What happens | When it ends |
|---|---|---|
| 1. Notice | The camera sees one person close by, standing still for 3 seconds | It greets them |
| 2. Talk | One question at a time: problem, name, since when, how bad | All four are known |
| 3. Choose | It picks Cardiology, Orthopedics, Internal Medicine or Pediatrics | |
| 4. Confirm | "So it's knee pain for a week. I'll take you to Orthopedics, okay?" | The person says yes |
| 5. Drive | "Please follow me", then it drives on a saved map | It arrives |
| 6. Arrive | It says where they are, by name. The nurses already see the check-in | The sentence is over |
| 7. Return | It drives back to reception | Ready for the next person |

Other ways a visit can go:

- **Only directions:** no questions and no check-in. It just drives there.
- **Asks for a person:** staff are called.
- **Walks away:** after 90 seconds of silence the visit resets (30 seconds if they never answered).
- **All AI models fail:** it says so and points to the reception desk.

## The conversation

The conversation is a small map of steps made with LangGraph (`code/services/agent/intake.py`).

```mermaid
flowchart TD
    A[Patient says something] --> B{Emergency phrase?}
    B -- yes --> E[Alert the nurses now]
    B -- no --> C[AI reads the whole conversation<br/>and fills in the facts]
    C --> D{AI sees danger?}
    D -- yes --> E
    D -- no --> F{All four facts known?}
    F -- no --> G[Ask one question] --> A
    F -- yes --> H[Choose the department]
    H --> I{Patient agrees?}
    I -- yes --> J[Please follow me]
    I -- something is wrong --> B
    I -- still unclear after a few tries --> K[Call a staff member]
```

**The AI suggests, the code decides.** After every AI answer, normal code checks it:

- only one question in each reply, and never the same question twice in a row
- it may only promise places that are on the robot's map
- a fact that is already known is kept, even if another AI model forgets it
- the name is asked at most three times, then the visit goes on without it

This matters because eight different AI models can answer, and the small ones make more mistakes.

## Emergencies

There are two checks, and either one is enough:

1. **A list of clear phrases** ("can't breathe", "not breathing"). It is instant and works even when the AI is
   down. It understands "no" and "don't", so "I **don't** have chest pain now" is not an alarm.
2. **The AI** judges every message for danger signs that are not on the list.

Then:

- The nurses' page turns red and beeps. A nurse chooses a name and types a password.
- The robot tells the patient which nurse is coming.
- If nobody accepts within 30 seconds, the robot says the request was sent and is free again. The nurses'
  page keeps beeping until someone accepts.

## Eight AI models in a line

The team uses free plans, and each has limits. `usage.py` counts requests and tokens, and skips a model
**before** it reaches its limit. The order is in `code/assistant/config.py`:

1. Gemini 3.1 Flash Lite
2. Gemini 3.5 Flash Lite
3. Gemma 4 26B
4. Gemma 4 31B
5. Gemini Robotics-ER 2
6. Gemini 3 Flash
7. Gemini Helium
8. gpt-oss-20b on Groq (another company, so it still works if Google is down)

Every request carries the full conversation and the known facts, so a new model continues where the last one
stopped.

## The web pages

| Page | Port | For | Shows |
|---|---|---|---|
| Control page | 8080 | The team | Map, drive by hand, save rooms, start and stop |
| Face | 8090 | The patient, on the iPad | Eyes, mouth, what the robot says, keyboard |
| Nurses' page | 8765 | Nurses | Alarms and today's check-ins |

The face and the nurses' page use https: browsers allow a microphone only on https, and passwords must not
travel in plain text.

## Driving

Navigation runs in ROS 1 Melodic, in its own package on the robot. That package and the control page are not in this
repository.

1. **Map once:** drive by hand while `gmapping` builds the map from the lidar.
2. **Save the rooms:** stand at each department and press "Save here".
3. **Know the position:** `amcl` compares the lidar with the map. The wheels and the IMU are combined by a filter
   (EKF), because the wheels alone counted turns about 1.23 times too large.
4. **Drive:** `move_base` plans a path around obstacles.

MediGuide does not use ROS directly. It sends simple web requests to the control page ("go to room 1"), so the
conversation also runs on any laptop, with pretend drives.

## Where each job is in the code

| Job | File in `code/` |
|---|---|
| Lead the visit | `services/agent/visits.py` |
| Hold the conversation | `services/agent/intake.py`, `prompts.py` |
| Emergency phrases | `services/agent/safety.py`, `assistant/config.py` |
| Choose an AI model | `services/agent/llm.py`, `usage.py` |
| Hear and speak | `services/agent/listen.py`, `speech.py`, `voice.py` |
| Face page | `services/agent/mediguide_robot.py`, `robot_page.html` |
| Nurses' page | `services/dashboard/server.py`, `nurses.py` |
| Records, 24 hours | `services/agent/records.py` |
| Ask the robot to drive | `services/agent/navigation.py` |
| See who is waiting | `ros_ws/src/person_waiting/scripts/` |
