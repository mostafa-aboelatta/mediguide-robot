"""The nurses who may accept an emergency on the nurses' station, each with a password.

    python services/dashboard/nurses.py add Mona        asks for Mona's password (twice, not shown)
    python services/dashboard/nurses.py remove Mona
    python services/dashboard/nurses.py list
    python services/dashboard/nurses.py sync            nurses.txt -> nurses.json (robot/deploy.py does it)

The usual way: write "Name = password" lines in nurses.txt on the laptop (next to .env), then run
robot/deploy.py. It turns each new password into a hash in nurses.json, puts "(saved)" in place of
the password in nurses.txt, and copies nurses.json (never nurses.txt) to the robot. nurses.txt is
the list: a nurse whose line is gone is removed; a new password over "(saved)" replaces the old one.
Passwords are never stored, only a salted hash of each (PBKDF2), so nurses.json does not reveal them.
On the robot itself: cd ~/mediguide && .venv/bin/python services/dashboard/nurses.py add Mona
(the next deploy from the laptop replaces the robot's list with the laptop's).
"""
import getpass
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "agent"))
from llm import config              # noqa: E402

ROUNDS = 200_000
MIN_LENGTH = 4
_lock = threading.Lock()


def _load():
    try:
        with open(config.NURSES_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save(accounts):
    path = config.NURSES_FILE
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(accounts, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), ROUNDS).hex()


def clean_name(name):
    """The name as the robot says it: letters, spaces, dots, dashes and apostrophes, at most 40."""
    return " ".join("".join(c for c in str(name or "") if c.isalpha() or c in " .-'").split())[:40]


def names():
    return sorted(_load(), key=str.lower)


def check(name, password):
    """True if this nurse exists and this is her or his password."""
    account = _load().get(name)
    if not account or not password:
        return False
    return hmac.compare_digest(_hash(str(password), account["salt"]), account["hash"])


def add(name, password):
    name = clean_name(name)
    if not name:
        raise ValueError("the name needs letters")
    if len(password) < MIN_LENGTH:
        raise ValueError(f"the password needs at least {MIN_LENGTH} characters")
    salt = secrets.token_hex(16)
    with _lock:
        accounts = _load()
        accounts[name] = {"salt": salt, "hash": _hash(password, salt)}
        _save(accounts)
    return name


def remove(name):
    with _lock:
        accounts = _load()
        found = accounts.pop(name, None) is not None
        if found:
            _save(accounts)
    return found


SAVED = "(saved)"
TXT_FILE = os.path.join(os.path.dirname(config.NURSES_FILE), "nurses.txt")
TXT_HEAD = """# The nurses who may accept an emergency on the nurses' station, one per line:
#
#     Mona = her password
#
# robot/deploy.py turns each password into a hash (nurses.json, which goes to the robot) and then writes
# (saved) here instead of it, so no password stays readable on this laptop. Change a password: write the
# new one over (saved). Remove a nurse: delete the line. At least 4 characters; the name is said out loud
# by the robot ("Nurse Mona is coming"), so write it as it should sound. Lines starting with # are notes.
"""


def sync(txt=TXT_FILE):
    """nurses.txt -> nurses.json. Returns (set or changed names, removed names, problems).
    Never prints or returns a password."""
    if not os.path.exists(txt):
        return [], [], []
    with open(txt, encoding="utf-8-sig") as f:
        lines = f.read().splitlines()
    wanted, changed, problems, out = [], [], [], []
    for n, line in enumerate(lines, 1):
        text = line.strip()
        if not text or text.startswith("#"):
            out.append(line)
            continue
        if "=" not in text:
            problems.append(f"line {n}: no '=' (write: Name = password)")
            out.append(line)
            continue
        raw_name, password = text.split("=", 1)
        name, password = clean_name(raw_name), password.strip()
        if not name:
            problems.append(f"line {n}: the name needs letters")
            out.append(line)
            continue
        wanted.append(name)
        if password == SAVED:
            if name not in _load():
                problems.append(f"line {n}: {name} has no saved password: write one over (saved)")
            out.append(f"{name} = {SAVED}")
            continue
        try:
            add(name, password)
            changed.append(name)
            out.append(f"{name} = {SAVED}")
        except ValueError as e:
            problems.append(f"line {n}: {name}: {e}")
            out.append(f"{name} = ")         # the too-short password is not kept here either
    removed = [name for name in names() if name not in wanted]
    for name in removed:
        remove(name)
    with open(txt, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out).rstrip("\n") + "\n")
    return changed, removed, problems


def make_txt(txt=TXT_FILE):
    """An empty nurses.txt with the explanation, if there is none yet."""
    if not os.path.exists(txt):
        with open(txt, "w", encoding="utf-8", newline="\n") as f:
            f.write(TXT_HEAD + "\n")
    return txt


def main(argv):
    if len(argv) >= 1 and argv[0] == "sync":
        changed, removed, problems = sync()
        print(f"saved: {', '.join(changed) or '-'} | removed: {', '.join(removed) or '-'} | "
              f"all: {', '.join(names()) or '(none)'}")
        for p in problems:
            print("  problem:", p)
        return 1 if problems else 0
    if len(argv) >= 1 and argv[0] == "list":
        print("\n".join(names()) or "(no nurses yet)")
        return 0
    if len(argv) >= 2 and argv[0] in ("add", "remove"):
        name = " ".join(argv[1:])
        if argv[0] == "remove":
            print(("removed " + name) if remove(name) else ("no nurse called " + name))
            return 0
        password = getpass.getpass(f"Password for {name}: ")
        if password != getpass.getpass("Again: "):
            print("The two passwords are different: nothing changed.")
            return 1
        try:
            print(f"{add(name, password)} can now accept emergencies (file: {config.NURSES_FILE})")
        except ValueError as e:
            print(f"Not added: {e}.")
            return 1
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
