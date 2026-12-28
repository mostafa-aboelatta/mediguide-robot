"""Navigation: drive the robot to a department, and back home.

The Jetson already runs ROS and a small web server (web_control.py in its service_robot
package, http://<jetson>:8080). This file only talks to that web server, so nothing here
needs ROS, and it runs on any computer on the same Wi-Fi:

    GET  /state                          where the robot is, its rooms, and what it is doing
    POST /room_go  {"name": "room3"}     drive to a saved room ("home" = the start position)
    POST /cancel                         stop

The robot knows room1, room2...; the chat knows "cardiology", "pediatrics"... They are matched
by the room's NAME on the robot's page: name room1 "Cardiology" there and it is found.

    python navigation.py                 which departments the robot can reach (does not drive)
    python navigation.py go cardiology   DRIVE there
    python navigation.py go home         DRIVE home

ROBOT_URL in .env is the robot's address. Without it the drives are only simulated.
"""
import http.client
import json
import math
import sys
import time
import urllib.error
import urllib.request

from llm import config

ROBOT_HOME = "home"      # what the robot calls config.HOME
POLL_SECONDS = 0.5       # how often to ask the robot how it is doing
LOST_SECONDS = 30        # Wi-Fi may drop this long during a drive before giving up
NEAR_METRES = 0.4        # close enough, when the robot stopped without saying "reached"


class NavError(Exception):
    """The robot did not get there.

    reason: no_room   this place has no saved room on the robot
            offline   the robot does not answer
            not_ready navigation is not running yet, or the robot refused the goal
            failed    no path, or the robot got stuck
            cancelled someone pressed STOP or drove it by hand
            timeout   it took too long
    moved:  False if the robot never started, so it is still where it was.
    """

    def __init__(self, reason, text, moved=True):
        super().__init__(text)
        self.reason, self.moved = reason, moved


def department_from_log(log_path):
    """The destination in a saved visit log ("Department: cardiology"), or None."""
    found = None
    with open(log_path, encoding="utf-8") as f:
        for line in f:
            if line.startswith("Department:"):
                found = line.split(":", 1)[1].strip()
    return found or None


def _plain(name):
    """A name the way the robot stores it: letters, digits, spaces, - and ', at most 24 characters."""
    kept = "".join(c for c in name if c.isalnum() or c in " -'")
    return " ".join(kept.split())[:24].strip().lower()


def find_room(place, state):
    """The robot's room id for a department or place ("cardiology" -> "room1"), or None."""
    if place in (config.HOME, ROBOT_HOME):
        return ROBOT_HOME
    if place in config.NAV_ROOMS:
        return config.NAV_ROOMS[place]
    labels = {_plain(label): room for room, label in (state.get("room_labels") or {}).items()}
    names = [place, config.DEPARTMENT_SPOKEN.get(place, place)] + config.PLACE_ALIASES.get(place, [])
    for name in names:
        if _plain(name) in labels:
            return labels[_plain(name)]
    return None


class Navigator:
    """Drives the real robot through its web server."""

    def __init__(self, url, timeout=config.NAV_TIMEOUT_SECONDS):
        self.url, self.timeout = url.rstrip("/"), timeout
        self.driving = False

    # ---- talking to the robot ----
    def _ask(self, path, data=None, seconds=5):
        body = None if data is None else json.dumps(data).encode()
        request = urllib.request.Request(self.url + path, data=body,
                                         headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=seconds) as reply:
            return json.loads(reply.read() or b"{}")

    def state(self):
        return self._ask("/state")

    def cancel(self):
        """Stop the robot. Returns False if it could not be told."""
        for _ in range(3):
            try:
                self._ask("/cancel", {}, seconds=3)
                return True
            except (OSError, ValueError, http.client.HTTPException):
                time.sleep(0.3)
        return False

    # ---- driving ----
    def check(self, place):
        """Can the robot drive there now? Returns (room id, [x, y, heading]) or raises NavError."""
        for attempt in range(3):
            try:
                state = self.state()
                break
            except (OSError, ValueError, http.client.HTTPException) as e:
                if attempt == 2:
                    raise NavError("offline", f"the robot at {self.url} does not answer ({e})", moved=False)
                time.sleep(1)
        room = find_room(place, state)
        if room is None:
            raise NavError("no_room", f"no room on the robot is named '{place}'", moved=False)
        spot = state.get("home") if room == ROBOT_HOME else (state.get("rooms") or {}).get(room)
        if not spot:
            raise NavError("no_room", f"'{place}' is {room}, but its location was never saved", moved=False)
        if not state.get("nav_ready"):
            raise NavError("not_ready", "navigation is not running on the robot yet", moved=False)
        return room, spot

    def go(self, place, on_start=None):
        """Drive there and return once the robot has arrived. Raises NavError if it doesn't."""
        room, spot = self.check(place)
        print(f"[nav] driving to {place} ({room})", flush=True)
        self.driving = True
        try:
            self._send_goal(room)
            if on_start:
                on_start()
            self._wait(spot)
        finally:
            self.driving = False
        print(f"[nav] arrived at {place}", flush=True)

    def _send_goal(self, room):
        for attempt in range(3):           # sending the same room twice is harmless
            try:
                self._ask("/room_go", {"name": room})
                return
            except urllib.error.HTTPError as e:      # the robot answered "no", with the reason
                try:
                    why = json.loads(e.read()).get("msg")
                except ValueError:
                    why = None
                raise NavError("not_ready", why or str(e), moved=False)
            except (OSError, ValueError, http.client.HTTPException) as e:
                if attempt == 2:
                    self.cancel()          # it may have heard us even though we heard nothing
                    raise NavError("offline", f"the robot does not answer ({e})")
                time.sleep(1)

    def _wait(self, spot):
        started = last_heard = time.monotonic()
        stopped_at = None
        while True:
            time.sleep(POLL_SECONDS)
            now = time.monotonic()
            if now - started > self.timeout:
                self.cancel()
                raise NavError("timeout", f"not there after {self.timeout} s")
            try:
                state = self.state()
            except (OSError, ValueError, http.client.HTTPException) as e:
                if now - last_heard > LOST_SECONDS:
                    self.cancel()
                    raise NavError("offline", f"lost the robot during the drive ({e})")
                continue                   # a short Wi-Fi drop: the robot keeps driving by itself
            last_heard = now

            goal, doing = state.get("goal"), state.get("nav") or ""
            if goal:
                if math.hypot(goal[0] - spot[0], goal[1] - spot[1]) > 0.05:
                    raise NavError("cancelled", "someone sent the robot somewhere else")
                stopped_at = None
                continue
            if doing.endswith("reached"):
                return
            if "cancelled" in doing:
                raise NavError("cancelled", doing)
            if "failed" in doing or "rejected" in doing:
                raise NavError("failed", doing)
            # No goal and no result (e.g. it was already there): decide by where it stands.
            stopped_at = stopped_at or now
            if now - stopped_at > 3:
                here = state.get("robot")
                if here and math.hypot(here[0] - spot[0], here[1] - spot[1]) <= NEAR_METRES:
                    return
                raise NavError("failed", f"the robot stopped early ({doing})")


class SimulatedNavigator:
    """No robot: every drive takes a few seconds and always arrives."""

    driving = False

    def go(self, place, on_start=None):
        print(f"[nav] (simulated) driving to {place}...", flush=True)
        if on_start:
            on_start()
        time.sleep(4)

    def cancel(self):
        return True


def make_navigator():
    return Navigator(config.ROBOT_URL) if config.ROBOT_URL else SimulatedNavigator()


def report():
    """Print which departments and places the robot can reach. Does not drive."""
    if not config.ROBOT_URL:
        print("ROBOT_URL is not set in .env: drives are simulated. Example: ROBOT_URL=http://<robot>:8080")
        return False
    robot = Navigator(config.ROBOT_URL)
    try:
        state = robot.state()
    except (OSError, ValueError, http.client.HTTPException) as e:
        print(f"The robot at {config.ROBOT_URL} does not answer: {e}")
        print("Is the Jetson on, and is this computer on the same Wi-Fi?")
        return False
    print(f"Robot: {config.ROBOT_URL}   navigation ready: {'yes' if state.get('nav_ready') else 'NO'}"
          f"   battery: {state.get('battery')} V")
    if not state.get("saved_map"):
        print("WARNING: the robot is making a new map. Rooms saved before it was started are in the wrong")
        print("         place now. Start it on a saved map:  ~/nav_start.sh ~/maps/<name>.yaml")
    places = config.DEPARTMENTS + [p for p in config.GUIDE_PLACES if p != config.HOME]
    missing = 0
    for place in places:
        room = find_room(place, state)
        if room is None:
            status = "no room has this name"
        elif room not in (state.get("rooms") or {}):
            status = f"{room}: location not saved yet"
        else:
            status = f"ok ({room})"
        missing += not status.startswith("ok")
        print(f"  {place:28} {status}")
    print(f"{len(places) - missing} of {len(places)} can be reached. For the others the robot asks staff to help.")
    return missing == 0


def main(args):
    if args and args[0] == "go" and len(args) > 1:
        try:
            make_navigator().go(" ".join(args[1:]).lower())
        except NavError as e:
            print(f"[nav] {e.reason}: {e}")
            return 1
        return 0
    if args:
        print(__doc__)
        return 2
    return 0 if report() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
