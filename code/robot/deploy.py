"""Copy MediGuide from this laptop to the robot, in one go. Run it after every change:

    python robot/deploy.py                  to jetson@<the address in ROBOT_URL in .env>
    python robot/deploy.py jetson@<robot>   somewhere else

It copies into ~/mediguide on the robot: the program (assistant/, services/), the person
detection (ros_ws/.../person_waiting/scripts), robot/ (these scripts and the camera model) and
.env with the API keys (readable only by the robot's user). Nothing else on the robot is changed,
and the robot's .venv, logs and records stay as they are. Then restart MediGuide there:
    ssh jetson@<robot> "bash ~/mediguide/robot/stop.sh; bash ~/mediguide/robot/start.sh"
The first time, also run robot/setup_env.sh there (see docs/setup.md).
"""
import io
import os
import re
import subprocess
import sys
import tarfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DIRS = {"__pycache__", "logs", ".venv", ".git"}
PARTS = [  # (folder, which files)
    ("assistant", (".py",)),
    ("services/agent", (".py", ".html")),
    ("services/dashboard", (".py",)),
    ("ros_ws/src/person_waiting/scripts", (".py",)),
    ("robot", (".sh", ".py", ".txt", ".md", ".onnx")),
]


def robot_address():
    if len(sys.argv) > 1:
        return sys.argv[1]
    try:
        with open(os.path.join(ROOT, ".env"), encoding="utf-8") as f:
            m = re.search(r"^ROBOT_URL\s*=\s*https?://([^:/\s]+)", f.read(), re.M)
    except OSError:
        m = None
    if not m:
        sys.exit("Which robot? Put ROBOT_URL=http://<robot>:8080 in .env, or: python robot/deploy.py jetson@<robot>")
    return "jetson@" + m.group(1)


def nurses():
    """nurses.txt (on this laptop) -> nurses.json: the passwords become hashes before anything is copied."""
    sys.path.insert(0, os.path.join(ROOT, "services", "dashboard"))
    import nurses as accounts
    changed, removed, problems = accounts.sync()
    for p in problems:
        print("nurses.txt:", p)
    if problems:
        sys.exit("Fix nurses.txt first: nothing was copied.")
    if changed or removed:
        print(f"nurses: saved {', '.join(changed) or '-'}; removed {', '.join(removed) or '-'}")
    print("nurses who can accept emergencies:", ", ".join(accounts.names()) or "(none yet: add them in nurses.txt)")


def files():
    for folder, endings in PARTS:
        for here, dirs, names in os.walk(os.path.join(ROOT, folder)):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for name in sorted(names):
                if name.endswith(endings) and not name.startswith("test_"):
                    yield os.path.relpath(os.path.join(here, name), ROOT).replace(os.sep, "/")
    if os.path.exists(os.path.join(ROOT, ".env")):
        yield ".env"
    if os.path.exists(os.path.join(ROOT, "nurses.json")):
        yield "nurses.json"                    # hashes only; nurses.txt with the passwords stays here


def bundle(paths):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for path in paths:
            with open(os.path.join(ROOT, path), "rb") as f:
                data = f.read()
            if path.endswith(".sh"):
                data = data.replace(b"\r\n", b"\n")      # Windows line ends break bash scripts
            info = tarfile.TarInfo(path)
            info.size = len(data)
            info.mode = 0o755 if path.endswith(".sh") else 0o600 if path in (".env", "nurses.json") else 0o644
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def main():
    target = robot_address()
    nurses()
    paths = list(files())
    data = bundle(paths)
    print(f"copying {len(paths)} files ({len(data) // 1024} KB) to {target}:~/mediguide ...")
    done = subprocess.run(["ssh", target, "mkdir -p ~/mediguide && tar -xzf - -C ~/mediguide && chmod 600 ~/mediguide/.env ~/mediguide/nurses.json 2>/dev/null; true"],
                          input=data)
    if done.returncode:
        sys.exit(f"copy failed (ssh exit code {done.returncode})")
    print("done. Restart MediGuide on the robot:")
    print(f'    ssh {target} "bash ~/mediguide/robot/stop.sh; bash ~/mediguide/robot/start.sh"')


if __name__ == "__main__":
    main()
