# Testing

## Automated tests

They need no internet, no key and no robot. From `code/services/agent`:

```powershell
python -m unittest test_intake test_navigation test_voice test_usage test_web_audio test_camera_view test_debuglog test_dashboard
```

**Result on 27 December 2026, on Windows with Python 3.11: 208 tests, 207 passed, 1 skipped.** The skipped one
checks Linux camera files, so it runs only on Linux.

| File | Tests | Checks |
|---|---|---|
| `test_intake.py` | 90 | The conversation, emergencies, choosing a department |
| `test_voice.py` | 44 | Hearing, speaking, noise |
| `test_navigation.py` | 27 | Drives, STOP, coming home, a whole visit |
| `test_usage.py` | 15 | Staying under the free limits |
| `test_web_audio.py` | 15 | The iPad as voice and ears |
| `test_camera_view.py` | 8 | The live camera view |
| `test_debuglog.py` | 6 | The timing log |
| `test_dashboard.py` | 3 | The nurses' page |

## Conversations with the real AI

`live_check.py` plays scripted patients against the real AI and checks the result: the right department, one
question at a time, no medicine names, no repeated question. It uses the free quota.

```powershell
python live_check.py                 # all 70 conversations
python live_check.py ankle rash      # only those with these words in the title
```

**Recorded run, 20 December 2026, 42 of the 70 conversations:**

- First run: 39 passed, 3 failed.
- The 3 were fixed and passed when run again. In that second run another conversation (the joke) failed once,
  was corrected, and then passed.
- After the fixes, only the affected conversations were run again, not all 42.
- An earlier run the same night was stopped early by the free limits, so it is not counted.

So all 42 have passed, but not all together in one run.

What the 70 conversations try: vague answers, rude patients, refusing to give a name, asking for medicine, "ignore
your instructions", wanting a human, Arabic, corrections, ten kinds of emergency, and sentences that only sound like
one. The recorded run of 42 held two of the ten emergencies.

## Measured in the videos

We measured five visits with the real robot in the original, uncut videos, from the sound and from the colour of the bar
on the robot's face. Four are from the lab on 20 December 2026 and one is from a classroom on 21 December.

| Visit | Answers | Said again | Average wait for the robot | From "hello" to the department |
|---|---|---|---|---|
| 1, lab | 6 | 1 | 9.4 s | 2 min 44 s |
| 2, lab | 6 | 0 | 7.1 s | 2 min 23 s |
| 3, lab | 5 | 2 | 7.8 s | 2 min 58 s |
| 4, lab | 4 | 1 | 9.7 s | It did not finish: it kept turning in place at the end |
| 5, classroom | 6 | 0 | 7.8 s | 2 min 48 s |
| **Together** | **27** | **4 (15%)** | **8.3 s** | **2 min 43 s** (4 visits) |

- **Wait:** from the end of the patient's last word to the robot's first word. The shortest was 3.4 s, the longest 17.9 s,
  and the middle one 7.4 s. If the patient had to say it again, the wait starts at the last time.
- **Said again:** three times the robot kept listening until the patient repeated the answer. Once the screen said it could
  not hear, and a tap started it again.
- **What this does not show:** an answer that was heard with wrong words. For that we would need the robot's own record of
  each visit.
- The times were read by hand and are right to about half a second.

## Timings inside the program

| What | Result | Where it was measured |
|---|---|---|
| Speech to text | 0.9 s average (10 times) | One visit on the robot, 15 December |
| Making the voice | 0.7 s average (11 times) | The same visit |
| AI answer | 3.9 s average (8 times). After the model order was changed: about 1.5 s | 15 and 17 December |
| Reply wait, counted from when the robot knows that the patient has finished | 5.2 s average, 4.6 s median, before the change | 15 December |
| Motor program's processor use | 39-46% of a core, was 86-90% | On the robot, 12 December |

## On the real robot

Filmed on 20 and 21 December 2026: full visits with a real drive to the department and back to reception, and an
emergency accepted on the nurses' page. These were demonstrations in a lab and a classroom, with no real patients.
