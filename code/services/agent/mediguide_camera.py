"""MediGuide demo: camera first, then the chat, then the camera again.

1. The camera waits. When someone stands near it for 3 s (a person request),
   the camera closes and the chat window appears.
2. The patient speaks or types to MediGuide until they are guided and the robot is back
   at reception (or an emergency / staff / reset ends the visit).
3. The chat hides and the camera opens again for the next person.

Run:  python mediguide_camera.py               (laptop camera 0)
      python mediguide_camera.py 1             (another camera)
      python mediguide_camera.py video.mp4     (a recorded video)
Test the microphone first:  python listen.py
Detection is Seif's home_test.run(). Esc in the camera window stops everything.
"""
import sys
import threading
import time
import os                                 # noqa: E402

PERSON_DIR = os.environ.get("PERSON_DIR") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..", "ros_ws", "src", "person_waiting", "scripts")
sys.path.insert(0, PERSON_DIR)

import home_test                          # noqa: E402

from mediguide_demo import App, UI        # noqa: E402

REARM_AFTER = 3     # seconds after the robot is back before the camera opens again


class CameraApp(App):
    """The chat window, shown only while someone is talking to the robot."""

    def __init__(self):
        super().__init__()
        self.root.unbind("<F2>")          # only the camera opens the chat
        self.root.withdraw()              # hidden at start

    def show_idle(self):
        super().show_idle()
        self.root.withdraw()              # hide again until the next person

    def person_request(self):
        if self.active:
            return
        self.root.deiconify()             # show the chat window
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(500, lambda: self.root.attributes("-topmost", False))
        super().person_request()
        self.root.focus_force()
        self.entry.focus_set()


def camera_cycle(app, source, preview):
    while True:
        requested = threading.Event()

        def on_request():
            requested.set()
            app.request_from_thread()

        print("[camera] ON: stand in front of the camera for 3 seconds")
        home_test.run(source, on_request=on_request, preview=preview, stop_after_request=True)

        if not requested.is_set():        # Esc in the camera window, or the video ended
            print("[camera] stopped")
            UI.put(app.root.destroy)
            return

        print("[camera] OFF: chat running")
        start = time.time()
        while not app.active and time.time() - start < 5:   # wait for the chat to open
            time.sleep(0.1)
        while app.active:                                    # wait until the visit is over
            time.sleep(0.2)
        print("[camera] visit over, robot back at reception")
        time.sleep(REARM_AFTER)


def main():
    args = [a for a in sys.argv[1:] if a != "--no-preview"]
    preview = "--no-preview" not in sys.argv
    source = (int(args[0]) if args[0].isdigit() else args[0]) if args else 0

    app = CameraApp()
    threading.Thread(target=camera_cycle, args=(app, source, preview), daemon=True).start()
    app.run()


if __name__ == "__main__":
    main()
