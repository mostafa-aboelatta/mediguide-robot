"""Person-waiting check with a camera or a video.

Alone:      python home_test.py              (laptop camera 0)
            python home_test.py 1            (another camera)
            python home_test.py video.mp4    (a recorded video)
            python home_test.py 0 yolov8n-320.onnx   (the robot's model, through OpenCV)
From code:  run(source, on_request=...)  -> on_request() is called when someone
            stands near the camera for 3 s (a "person request").

Two ways to run YOLO: a .pt model through PyTorch (ultralytics, the laptop), or the same model
converted to .onnx through OpenCV alone (the Jetson, where PyTorch does not install).
"""
import os
import sys
import time

# Windows: without this a USB webcam can take 20 s to open, or give no picture. Must come before cv2.
os.environ.setdefault('OPENCV_VIDEOIO_MSMF_ENABLE_HW_TRANSFORMS', '0')

import cv2
import numpy as np

from core import DwellDetector

NEAR_RATIO = 0.5    # near = the person's box is taller than half the frame
HERE = os.path.dirname(os.path.abspath(__file__))
MODEL_PATH = os.path.join(HERE, 'yolov8n.pt') if os.path.exists(os.path.join(HERE, 'yolov8n.pt')) else 'yolov8n.pt'
CONFIDENCE = 0.25   # the same as ultralytics' default
OVERLAP = 0.7       # boxes overlapping more than this are one person (ultralytics' default)


class TorchPeople:
    """YOLO through PyTorch (ultralytics): frame -> person boxes (x1, y1, x2, y2)."""

    def __init__(self, path):
        from ultralytics import YOLO
        self.model = YOLO(path)

    def __call__(self, frame):
        result = self.model(frame, classes=[0], verbose=False)[0]
        return [tuple(int(v) for v in b) for b in result.boxes.xyxy.cpu().numpy()]


class OnnxPeople:
    """The same YOLO, converted to .onnx, through OpenCV only: frame -> person boxes.
    The picture is shrunk to the model's size (e.g. 320) with grey bars, like ultralytics does."""

    def __init__(self, path):
        self.net = cv2.dnn.readNetFromONNX(path)
        size = [int(s) for s in os.path.basename(path).replace('.', '-').split('-') if s.isdigit()]
        self.size = size[-1] if size else 640          # yolov8n-320.onnx -> 320

    def __call__(self, frame):
        h, w = frame.shape[:2]
        scale = self.size / float(max(h, w))
        nw, nh = int(round(w * scale)), int(round(h * scale))
        board = np.full((self.size, self.size, 3), 114, np.uint8)
        top, left = (self.size - nh) // 2, (self.size - nw) // 2
        board[top:top + nh, left:left + nw] = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_LINEAR)
        self.net.setInput(cv2.dnn.blobFromImage(board, 1 / 255.0, swapRB=True))
        out = np.asarray(self.net.forward()).reshape(84, -1)   # rows: x, y, w, h, then 80 classes
        keep = out[4] > CONFIDENCE                               # class 0 = person
        cx, cy, bw, bh = out[:4, keep]
        scores = out[4, keep]
        boxes = [[float((x - b / 2 - left) / scale), float((y - c / 2 - top) / scale), float(b / scale), float(c / scale)]
                 for x, y, b, c in zip(cx, cy, bw, bh)]
        people = []
        for i in np.array(cv2.dnn.NMSBoxes(boxes, scores.tolist(), CONFIDENCE, OVERLAP)).flatten():
            x, y, b, c = boxes[int(i)]
            people.append((max(0, int(x)), max(0, int(y)), min(w, int(x + b)), min(h, int(y + c))))
        return people


def detector(model_path=MODEL_PATH):
    return OnnxPeople(model_path) if model_path.endswith('.onnx') else TorchPeople(model_path)


def _still(small, last, now, checked_at, people, every_still):
    """True if YOLO can be skipped: nobody was there last time and the picture hasn't changed."""
    if last is None or people or now - checked_at > every_still:
        return False
    return float(cv2.absdiff(small, last).mean()) < 2.0


def _draw(frame, people, shown_until, paused):
    """The boxes (green: near, red: farther away) and the state, on the frame itself."""
    for (x1, y1, x2, y2), is_near in people:
        color = (0, 255, 0) if is_near else (0, 0, 255)
        cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
    if time.time() < shown_until:
        cv2.putText(frame, 'PERSON REQUESTING', (20, 40),
                    cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 255, 255), 3)
    elif paused:
        cv2.putText(frame, 'BUSY', (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 200, 0), 3)


def run(source=0, on_request=None, is_paused=None, on_nobody=None, nobody_seconds=20.0,
        preview=True, model_path=MODEL_PATH, stop_after_request=False,
        every=0.0, skip_still=False, on_frame=None, stop=None, live=None, live_fps=8.0):
    """Watch the camera and report person requests.

    on_request():  called once each time someone stands near for 3 s.
    is_paused():   return True while the robot is busy (a chat is open); no new requests then.
    on_nobody():   called while paused when nobody has been near for nobody_seconds.
    preview:       show the camera window with the boxes (Esc closes it).
    every:         at most one YOLO check per this many seconds (0: every frame). Saves processor.
    skip_still:    skip YOLO while nobody is there and the picture doesn't change (a check every 2 s anyway).
    on_frame(f):   gets each checked frame with the boxes drawn (e.g. for a web page).
    stop:          a threading.Event that ends the watch.
    live():        while it returns True (someone is watching on_frame's pictures), on_frame also
                   gets the frames between two checks, with the last boxes drawn, up to live_fps a
                   second: a smooth view. The YOLO checks stay as rare as every / skip_still make them.
    """
    cap = cv2.VideoCapture(source)
    if not cap.isOpened():
        print('[camera] could not open %r: close other apps using the camera, or try another index.' % (source,))
        return
    find_people = detector(model_path)
    dwell = DwellDetector(stand_seconds=3.0, move_px=40, cooldown_seconds=10.0)
    shown_until = 0
    last_near = time.time()
    checked_at, last_small, boxes = 0.0, None, []
    people, paused, pictured_at = [], False, 0.0

    def live_picture(frame, now):
        """A frame between two checks, for someone watching: the last boxes on a fresh picture."""
        nonlocal pictured_at
        if on_frame and live and now - pictured_at >= 1.0 / live_fps and live():
            _draw(frame, people, shown_until, paused)
            on_frame(frame)
            pictured_at = now

    while not (stop and stop.is_set()):
        ok, frame = cap.read()
        if not ok:
            break

        now = time.time()
        if now - checked_at < every:
            live_picture(frame, now)
            continue                             # read on, so the next check gets a fresh picture
        h, w = frame.shape[:2]
        small = cv2.cvtColor(cv2.resize(frame, (64, 48)), cv2.COLOR_BGR2GRAY) if skip_still else None
        if skip_still and _still(small, last_small, now, checked_at, boxes, 2.0):
            live_picture(frame, now)
            continue
        boxes = find_people(frame)
        checked_at, last_small = now, small

        people = []
        for x1, y1, x2, y2 in boxes:
            is_near = (y2 - y1) / float(h) > NEAR_RATIO
            people.append(((x1, y1, x2, y2), is_near))
        if any(near for _, near in people):
            last_near = now

        paused = bool(is_paused and is_paused())
        if paused:
            dwell.anchor = None              # no new request while busy
            dwell.anchor_time = None
            requesting = False
            if on_nobody and now - last_near > nobody_seconds:
                on_nobody()
                last_near = now
        else:
            requesting, _ = dwell.update(people, now)

        if requesting:
            shown_until = now + 2
            if on_request:
                on_request()
            if stop_after_request:
                break                        # close the camera: the chat takes over
        if preview or on_frame:
            _draw(frame, people, shown_until, paused)
        if on_frame:
            on_frame(frame)
            pictured_at = now
        if preview:
            cv2.imshow('test', frame)
            if cv2.waitKey(1) == 27:
                break

    cap.release()
    if preview:
        cv2.destroyAllWindows()


if __name__ == '__main__':
    source = 0
    if len(sys.argv) > 1:
        source = int(sys.argv[1]) if sys.argv[1].isdigit() else sys.argv[1]
    run(source, model_path=sys.argv[2] if len(sys.argv) > 2 else MODEL_PATH)
