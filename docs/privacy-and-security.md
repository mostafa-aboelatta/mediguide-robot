# Privacy and security

## Patient information

| | |
|---|---|
| What is asked | The problem, name, since when, how bad. Never a phone number, ID or insurance. |
| Where it is saved | On the robot only |
| For how long | 24 hours, then it is deleted automatically |
| Directions only | Nothing is saved as a check-in |

**What leaves the robot:** the recorded answer goes to a speech-to-text service, the conversation text goes to the
AI service, and the robot's sentences go to a text-to-speech service. With free plans, the provider may use this data
to improve its products. **For real patients this would not be acceptable.** It needs a paid plan with a data
agreement, or AI that runs on site.

## Protection we have

- Nurse passwords are stored only as salted hashes (PBKDF2).
- 5 wrong passwords lock that name for 60 seconds.
- The face and the nurses' page use https.
- Keys are in `.env`, which only the robot's own user can read, and which is never in git.

## Weak points, known

- The control page (8080) has no password. Anyone on the same Wi-Fi can drive the robot or switch it off.
- The face page has no password either. Anyone on the same Wi-Fi can read the conversation.
- Nurse passwords may be as short as 4 characters.
- The certificate is the robot's own, so browsers warn about it.

These are acceptable for a prototype on our own hotspot, and not for a hospital.

## Rules for this repository

1. Never commit `.env`, `nurses.json`, `nurses.txt`, `*.pem` or anything from a `logs` folder.
2. Run `python tools/check_secrets.py --env code/.env --public` before a push. It searches every file and the whole history.
3. If a secret is ever pushed, replace it at once. Deleting the file is not enough, because the history keeps it.
4. Screenshots use pretend data only: `tools/preview/` makes them.
