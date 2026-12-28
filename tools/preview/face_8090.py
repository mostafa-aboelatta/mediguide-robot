"""The MediGuide face page on this laptop, for screenshots: http://localhost:8090/
No camera, no microphone, pretend drives (talks to no robot). "Someone is waiting" starts a visit;
type answers in the keyboard bar. Uses the real MediGuide code in ../../code."""
import os, runpy, sys
AGENT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "code", "services", "agent")
os.environ.update(CAMERA="off", SPEAKER="web", LISTEN="0", ROBOT_URL="")
sys.path.insert(0, AGENT); os.chdir(AGENT)
runpy.run_path(os.path.join(AGENT, "mediguide_robot.py"), run_name="__main__")
