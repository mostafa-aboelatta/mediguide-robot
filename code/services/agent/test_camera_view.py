"""The 📷 camera view on the robot's page (2026-12-20: "the webpage lags when opening what the camera sees").

Before: a picture was made only when the person detector looked (every 0.4 s at most, and only every
2 s while nobody was there), 640 px wide; the page asked for one every 0.5 s whatever happened.
Now: while someone watches, fresh frames between two looks (the detector itself is not run more often),
480 px wide, and the age of each picture in an X-Age-Ms header.
"""
import http.client
import os
import sys
import threading
import time
import types
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "ros_ws", "src", "person_waiting", "scripts"))
import cv2                        # noqa: E402
import home_test                  # noqa: E402
import mediguide_robot            # noqa: E402


class FakeCamera:
    """30 pictures a second of an empty, still room (like the reception at night)."""
    def __init__(self, source):
        self.frame = np.full((480, 640, 3), 90, np.uint8)

    def isOpened(self):
        return True

    def read(self):
        time.sleep(1 / 30)
        return True, self.frame.copy()

    def release(self):
        pass


class LiveView(unittest.TestCase):
    def watch(self, live, seconds=1.5):
        looks, pictures, stop = [], [], threading.Event()

        def find_people(frame):
            looks.append(time.time())
            return []
        with mock.patch.object(home_test.cv2, "VideoCapture", FakeCamera), \
                mock.patch.object(home_test, "detector", lambda path: find_people):
            t = threading.Thread(target=home_test.run, kwargs=dict(
                source=0, preview=False, every=0.4, skip_still=True, stop=stop,
                on_frame=lambda f: pictures.append(time.time()), live=live), daemon=True)
            t.start()
            time.sleep(seconds)
            stop.set()
            t.join(2)
        return looks, pictures

    def test_nobody_watching_gives_pictures_only_when_the_detector_looks(self):
        looks, pictures = self.watch(live=None)
        self.assertEqual(len(looks), 1)            # a still, empty room: one look, then one every 2 s
        self.assertEqual(len(pictures), 1)

    def test_someone_watching_gets_a_smooth_view_without_more_looks(self):
        looks, pictures = self.watch(live=lambda: True)
        self.assertEqual(len(looks), 1)            # the detector is not run more often
        self.assertGreaterEqual(len(pictures), 8)  # about 8 a second instead of one every 2 s
        gaps = [b - a for a, b in zip(pictures, pictures[1:])]
        self.assertLess(max(gaps), 0.3)


class Pictures(unittest.TestCase):
    def test_the_picture_for_the_page_is_smaller(self):
        screen = types.SimpleNamespace(watching=lambda: True, jpeg=None, jpeg_at=0.0)
        mediguide_robot.RobotScreen.camera_frame(screen, np.zeros((480, 640, 3), np.uint8))
        picture = cv2.imdecode(np.frombuffer(screen.jpeg, np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(picture.shape[:2], (360, 480))
        self.assertAlmostEqual(screen.jpeg_at, time.time(), delta=1)

    def test_nothing_is_made_while_nobody_watches(self):
        screen = types.SimpleNamespace(watching=lambda: False, jpeg=None, jpeg_at=0.0)
        mediguide_robot.RobotScreen.camera_frame(screen, np.zeros((480, 640, 3), np.uint8))
        self.assertIsNone(screen.jpeg)

    def test_the_page_learns_how_old_the_picture_is(self):
        app = types.SimpleNamespace(jpeg=b"\xff\xd8 a picture", jpeg_at=time.time() - 0.25, camera_note="")
        server = ThreadingHTTPServer(("127.0.0.1", 0), mediguide_robot.make_handler(app))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            c = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
            c.request("GET", "/camera.jpg")
            r = c.getresponse()
            self.assertEqual((r.status, r.read()), (200, b"\xff\xd8 a picture"))
            self.assertAlmostEqual(int(r.getheader("X-Age-Ms")), 250, delta=200)
            app.jpeg = None
            app.camera_note = "no camera is plugged in: trying again in 10 s"
            c.request("GET", "/camera.jpg")                # same connection: no age on the "no picture" answer
            r = c.getresponse()
            self.assertEqual(r.status, 404)
            self.assertIsNone(r.getheader("X-Age-Ms"))
            self.assertIn(b"no camera is plugged in", r.read())
            c.close()
        finally:
            server.shutdown()
            server.server_close()


class Watching(unittest.TestCase):
    def run_watch(self, run):
        stop = threading.Event()
        screen = types.SimpleNamespace(camera_note="", jpeg=b"old", watching=lambda: True, active=False,
                                       camera_frame=lambda f: None, request_from_thread=lambda: None)
        fake = types.SimpleNamespace(run=run, MODEL_PATH="yolov8n.pt")
        with mock.patch.dict(sys.modules, {"home_test": fake}), \
                mock.patch.object(mediguide_robot.config, "CAMERA", "7"):
            t = threading.Thread(target=mediguide_robot.RobotScreen.watch_camera, args=(screen, stop), daemon=True)
            t.start()
            for _ in range(100):
                if "trying again" in screen.camera_note:
                    break
                time.sleep(0.02)
            stop.set()
            t.join(2)
        return screen

    def test_the_view_is_live_with_the_new_detector(self):
        got = {}

        def run(source, on_request, preview, model_path, stop_after_request, every, skip_still,
                on_frame, stop, live=None):
            got["live"] = live
        self.run_watch(run)
        self.assertTrue(callable(got["live"]) and got["live"]())

    def test_an_older_detector_without_live_still_works(self):
        calls = []

        def run(source, on_request, preview, model_path, stop_after_request, every, skip_still, on_frame, stop):
            calls.append(source)
        screen = self.run_watch(run)
        self.assertEqual(calls[:1], [7])
        self.assertIn("trying again in 10 s", screen.camera_note)
        self.assertIsNone(screen.jpeg)

    @unittest.skipUnless(os.name == "posix", "the /dev/video check is for the robot (Linux)")
    def test_an_unplugged_camera_says_so(self):
        screen = self.run_watch(lambda *a, **k: None)
        self.assertEqual(screen.camera_note, "no camera is plugged in: trying again in 10 s")


if __name__ == "__main__":
    unittest.main()
