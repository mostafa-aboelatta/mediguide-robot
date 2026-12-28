"""MediGuide on the robot, which has no screen, speaker or microphone of its own yet: a web page is
its face, voice and ears.

    bash ~/mediguide/robot/start.sh             on the Jetson (stop.sh stops it; the robot page's
                                                Chat tab on port 8080 has Start / Stop too)
    python mediguide_robot.py                   anywhere, for a try (CAMERA=off: no camera)

The page: https://<robot>:8090/ (the iPad on the robot). It is https because browsers allow a
microphone only there; start.sh makes the robot's own certificate, and each device warns about it
once (Advanced, then Proceed). http://<robot>:8090/ moves to it by itself. Without a certificate
(PAGE_CERT, PAGE_KEY), for a try on a laptop, the page is plain http://localhost:8090/.
It is the robot's face: eyes that blink and look around by themselves, a mouth that moves while it
talks, and an indicator (talking / listening / thinking) with what it says underneath.
With SPEAKER=web and MICROPHONE=web, one page (the laptop next to the robot) is the robot's voice
and ears: it plays every sentence and sends its microphone while the robot listens for an answer.
A page with a microphone always takes over from one without. Otherwise the robot's own speaker /
microphone (MIC_NAME) are used. The camera (CAMERA) waits for a patient.
    🎤 / ⌨️ / 💬  speak, type instead of speaking, the whole conversation
    "Someone is waiting" starts a visit without the camera; 📷 shows what the robot sees
Anyone on the robot's Wi-Fi who opens the page can read the chat.
"""
import json
import os
import queue
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import listen
import pageserver
import speech
from llm import config
from visits import UI, Visits

PERSON_DIR = os.environ.get("PERSON_DIR") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..", "ros_ws", "src", "person_waiting", "scripts")
REARM_AFTER = 3          # seconds after a visit before the camera looks for the next person
PAGE_GONE = 3.0          # a page that hasn't asked for news this long is gone
VIEW_WIDTH = 480         # the camera view's picture (the page shows it at most 420 px wide): small travels fast
AUDIO_GONE = 6.0         # ... for the page that is the voice and ears: longer, the Wi-Fi can pause that long
MIC_GONE = 15.0          # while the robot listens, it waits this long for that page to come back
CERT, KEY = os.environ.get("PAGE_CERT", ""), os.environ.get("PAGE_KEY", "")
SECURE = {"port": 0}     # SCREEN_PORT once it speaks https


class WebAudio:
    """Which page is the robot's voice and ears. One at a time, so two devices never talk over
    each other: the first page that asks keeps it while it keeps asking; when it is closed,
    another page takes over after AUDIO_GONE seconds. A page with a microphone always takes it
    from one without (an http page: browsers allow the microphone only on https)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.owner = None
        self.seen = 0.0
        self.mic = False          # the owner's microphone works

    def claim(self, page_id, has_mic):
        """Called on every question from a page that can play sound. True if it is the one."""
        with self.lock:
            now = time.time()
            taken = self.owner != page_id and now - self.seen < AUDIO_GONE
            if taken and not (has_mic and not self.mic):
                return False
            self.owner, self.seen, self.mic = page_id, now, has_mic
            return True

    def is_owner(self, page_id):
        with self.lock:
            return page_id is not None and page_id == self.owner and self.here()

    def here(self):
        return time.time() - self.seen < AUDIO_GONE


class WebSpeaker:
    """speech.OUTPUT on the robot: the page that is the robot's voice plays each sentence and
    says when it is over. Without such a page it fails at once, so speech.speak() moves on: the
    words are on the page anyway."""

    def __init__(self, audio, mic):
        self.audio, self.mic = audio, mic
        self.lock = threading.Lock()
        self.item = None          # what the page should be playing: {"id", "text", "audio"}
        self.sounds = {}          # id -> (bytes, type)
        self.done = set()
        self.count = 0

    def current(self):
        with self.lock:
            return dict(self.item) if self.item else None

    def finished(self, item_id):
        self.mic.sentence_over()
        with self.lock:
            self.done.add(item_id)

    def sound(self, item_id):
        with self.lock:
            return self.sounds.get(item_id)

    def __call__(self, text, sound, stop):
        if not self.audio.here():
            raise OSError("no page is the robot's speaker")
        with self.lock:
            self.count += 1
            item = {"id": self.count, "text": text, "audio": None}
            if sound:
                kind = "audio/wav" if sound[:4] == b"RIFF" else "audio/mpeg"
                self.sounds = {self.count: (sound, kind)}
                item["audio"] = "sound/%d" % self.count
            self.item = item
        end = time.time() + 8 + 0.12 * len(text)
        try:
            while not stop.is_set():
                with self.lock:
                    if item["id"] in self.done:
                        return
                if time.time() > end:
                    raise OSError("the page did not finish the sentence in time")
                if not self.audio.here():
                    raise OSError("the page with the speaker was closed")
                time.sleep(0.05)
        finally:
            with self.lock:
                if self.item is item:
                    self.item = None          # the page stops playing (also when cut off)
                self.done.discard(item["id"])


class WebMic:
    """listen.FRAMES on the robot: the microphone of the page that is the robot's ears. The page
    sends 16 kHz 16-bit sound while the robot listens for an answer; it is cut into the 30 ms
    pieces the speech detector works on."""

    KEEP = 66                     # at most 2 s waiting; older sound is dropped (a slow moment on the Wi-Fi)

    def __init__(self, audio):
        self.audio = audio
        self.lock = threading.Lock()
        self.pieces = queue.Queue()
        self.rest = b""
        self.said = 0.0           # when the robot's last sentence ended

    def feed(self, page_id, data):
        if not self.audio.is_owner(page_id):
            return False
        size = listen.FRAME * 2
        with self.lock:
            data = self.rest + data
            whole = len(data) // size * size
            self.rest = data[whole:]
            for i in range(0, whole, size):
                self.pieces.put(data[i:i + size])
            while self.pieces.qsize() > self.KEEP:
                self.pieces.get_nowait()
        return True

    def clear(self):
        with self.lock:
            self.rest = b""
            while not self.pieces.empty():
                self.pieces.get_nowait()

    def sentence_over(self):
        """The page stops recording while it plays and starts again the moment it is over."""
        self.clear()
        self.said = time.time()

    def frames(self, stop):
        # Right after the robot's sentence, what is there already is the start of the answer
        # (it often starts at once). Otherwise it is left over from before: listening again
        # after "I didn't catch that", or the Speak button.
        if time.time() - self.said > 1.0:
            self.clear()
        try:
            with speech.audio_turn():
                while not stop.is_set():
                    # a few seconds without news from the page is the Wi-Fi, not a closed page: keep listening
                    if not self.audio.mic or time.time() - self.audio.seen > MIC_GONE:
                        raise listen.NoMicrophone("no page with a microphone is open")
                    try:
                        yield self.pieces.get(timeout=0.2)
                    except queue.Empty:
                        pass
        finally:
            self.clear()              # the rest of this answer is not the next one


class RobotScreen(Visits):
    """The visit as the web page shows it. The show_... methods run on the main loop's thread;
    the web server's threads only read snapshot() and queue actions through UI."""

    def __init__(self, audio, speaker, mic):
        self.lock = threading.Lock()
        self.audio, self.speaker, self.mic = audio, speaker, mic
        self.screen = {"kind": "idle", "title": "", "body": "", "color": "black"}
        self.messages = []
        self.voice_line, self.voice_state = "", "off"
        self.camera_note = "camera off" if config.CAMERA == "off" else "starting the camera..."
        self.jpeg = None
        self.jpeg_at = 0.0        # when that picture was taken
        self.camera_wanted = 0.0  # when a page last showed the camera view
        super().__init__()

    # ---- what the page shows ----
    def show_idle_screen(self):
        with self.lock:
            self.screen = {"kind": "idle", "title": "Hello! :)", "body": "Waiting for someone...", "color": "black"}

    def show_card(self, title, body="", color="black"):
        with self.lock:
            self.screen = {"kind": "card", "title": title, "body": body, "color": color}

    def show_home_help(self):
        with self.lock:
            self.screen = {"kind": "home_help", "title": "I can't get back to reception",
                           "body": "Staff: please check my way, then press the button.", "color": "#e65100"}

    def show_chat(self):
        with self.lock:
            self.screen = {"kind": "chat", "title": "", "body": "", "color": "#101820"}
            self.messages = []

    def add(self, who, text):
        with self.lock:
            self.messages.append({"who": who, "text": text})

    def show_voice_line(self, line, state):
        with self.lock:
            self.voice_line, self.voice_state = line, state

    def snapshot(self, page_id=None, has_mic=False, camera_on=False):
        """page_id: a page that can play sound and maybe record (it was clicked once)."""
        if camera_on:
            self.camera_wanted = time.time()
        mine = bool(page_id) and self.audio.claim(page_id, has_mic)
        with self.lock:
            return {"screen": dict(self.screen), "messages": list(self.messages),
                    "voice_line": self.voice_line, "voice_state": self.voice_state, "busy": bool(self.busy),
                    "listening": self.voice_state in ("listening", "missed", "hearing", "reading"),
                    "can_answer": self.active and not self.busy, "active": self.active,
                    "can_leave": self.active and not self.guiding,     # the "Back to idle" button
                    "say": self.speaker.current() if mine else None,
                    "audio": "mine" if mine else "elsewhere" if self.audio.here() else "none",
                    "send_mic": mine and has_mic and config.MICROPHONE == "web"
                                and self.voice_state in ("listening", "missed", "hearing"),
                    "camera": self.camera_note, "picture": self.jpeg is not None, "listen": config.LISTEN,
                    "https": SECURE["port"], "mic_wanted": config.MICROPHONE == "web"}

    # ---- the camera ----
    def watching(self):
        return time.time() - self.camera_wanted < PAGE_GONE

    def camera_frame(self, frame):
        if self.watching():                                   # only while someone looks at it
            import cv2
            h, w = frame.shape[:2]
            if w > VIEW_WIDTH:
                frame = cv2.resize(frame, (VIEW_WIDTH, round(h * VIEW_WIDTH / w)), interpolation=cv2.INTER_AREA)
            ok, jpg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 65])
            if ok:
                self.jpeg, self.jpeg_at = jpg.tobytes(), time.time()

    def watch_camera(self, stop):
        """Camera on until someone stands in front of it for 3 s; off during the visit; again."""
        sys.path.insert(0, PERSON_DIR)
        import inspect
        import home_test
        source = int(config.CAMERA) if config.CAMERA.isdigit() else config.CAMERA
        model = config.PERSON_MODEL or home_test.MODEL_PATH
        # a smooth view while someone watches it (an older home_test.py without it still works)
        params = inspect.signature(home_test.run).parameters
        takes_live = "live" in params or any(p.kind is p.VAR_KEYWORD for p in params.values())
        extra = {"live": self.watching} if takes_live else {}
        while not stop.is_set():
            requested = threading.Event()

            def on_request():
                requested.set()
                self.request_from_thread()

            self.camera_note = "watching for a patient"
            try:
                home_test.run(source, on_request=on_request, preview=False, model_path=model,
                              stop_after_request=True, every=config.CAMERA_EVERY, skip_still=True,
                              on_frame=self.camera_frame, stop=stop, **extra)
            except Exception as e:
                print(f"[camera] {type(e).__name__}: {e}", file=sys.stderr)
            if stop.is_set():
                return
            if not requested.is_set():
                unplugged = isinstance(source, int) and os.name == "posix" and not os.path.exists(f"/dev/video{source}")
                self.camera_note = ("no camera is plugged in: trying again in 10 s" if unplugged
                                    else "the camera doesn't work: trying again in 10 s")
                self.jpeg = None
                stop.wait(10)
                continue
            self.camera_note = "off during the visit"
            self.jpeg = None
            start = time.time()
            while not self.active and time.time() - start < 5 and not stop.is_set():
                time.sleep(0.1)              # the visit opens
            while self.active and not stop.is_set():
                time.sleep(0.2)              # until it is over and the robot is back
            stop.wait(REARM_AFTER)


def make_handler(app):
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "robot_page.html"), "rb") as f:
        page = f.read()

    class Handler(BaseHTTPRequestHandler):
        # One connection for all of a page's questions, instead of a new one (and, on https, a new
        # handshake) every 0.25 s: that is several trips less each time on a weak Wi-Fi.
        protocol_version = "HTTP/1.1"
        timeout = 20                          # a connection that sends nothing is closed

        def log_message(self, *args):
            pass

        def reply(self, body, kind="application/json", code=200):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Cache-Control", "no-store")
            if getattr(self, "age_ms", None) is not None:
                self.send_header("X-Age-Ms", str(self.age_ms))
                self.age_ms = None
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            url = urlparse(self.path)
            ask = parse_qs(url.query)
            if url.path in ("/", "/index.html"):
                self.reply(page, "text/html; charset=utf-8")
            elif url.path == "/state":
                page_id = (ask.get("page") or [""])[0][:40] or None
                self.reply(app.snapshot(page_id, ask.get("mic") == ["1"], ask.get("camera") == ["1"]))
            elif url.path.startswith("/sound/") and url.path[7:].isdigit():
                found = app.speaker.sound(int(url.path[7:]))
                self.reply(*found) if found else self.reply({"msg": "gone"}, code=404)
            elif url.path == "/camera.jpg":
                jpeg, taken = app.jpeg, app.jpeg_at
                if jpeg:
                    self.age_ms = int((time.time() - taken) * 1000)    # how old the picture is (X-Age-Ms)
                    self.reply(jpeg, "image/jpeg")
                else:
                    self.reply({"msg": app.camera_note}, code=404)
            else:
                self.reply({"msg": "not found"}, code=404)

        def do_POST(self):
            size = min(int(self.headers.get("Content-Length") or 0), 64000)
            body = self.rfile.read(size)
            url = urlparse(self.path)
            path = url.path
            if path == "/audio":                   # the page's microphone: raw 16 kHz 16-bit sound
                page_id = (parse_qs(url.query).get("page") or [""])[0][:40]
                ok = app.mic.feed(page_id, body)
                self.reply({"ok": ok}, code=200 if ok else 409)
                return
            try:
                data = json.loads(body or b"{}")
            except ValueError:
                data = {}
            if path == "/answer":
                UI.put(lambda: app.answer(str(data.get("text", ""))[:500]))
            elif path == "/typing":
                UI.put(lambda: app.typing(bool(data.get("has_text"))))
            elif path == "/mic":
                UI.put(app.on_mic)
            elif path == "/visit":
                UI.put(app.person_request)            # "Someone is waiting", without the camera
            elif path == "/back_to_idle":
                UI.put(app.end_visit)                 # end the conversation, wait for the next patient
            elif path == "/go_home":
                app.go_home_pressed.set()
            elif path == "/said":
                app.speaker.finished(data.get("id"))
            else:
                self.reply({"msg": "not found"}, code=404)
                return
            self.reply({"ok": True})

    return Handler


def main():
    audio = WebAudio()
    mic = WebMic(audio)
    speaker = WebSpeaker(audio, mic)
    if config.SPEAKER == "web":
        speech.OUTPUT = speaker
    if config.MICROPHONE == "web":
        listen.FRAMES = mic.frames
    app = RobotScreen(audio, speaker, mic)
    handler = make_handler(app)
    server, secure = pageserver.make(("0.0.0.0", config.SCREEN_PORT), handler, CERT, KEY)
    if secure:
        SECURE["port"] = config.SCREEN_PORT
    threading.Thread(target=server.serve_forever, daemon=True).start()

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *a: stop.set())
    if config.CAMERA != "off":
        threading.Thread(target=app.watch_camera, args=(stop,), daemon=True).start()
    app.start()
    scheme = "https" if SECURE["port"] else "http"
    print(f"MediGuide is on: {scheme}://<this computer>:{config.SCREEN_PORT}/  "
          f"(speaker: {config.SPEAKER}, camera: {config.CAMERA}, "
          f"microphone: {'web' if config.MICROPHONE == 'web' else config.MIC_NAME or 'default'})",
          flush=True)
    try:
        while not stop.is_set():
            app.tick_once()
            stop.wait(0.1)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        app.quit()                         # never leave the robot driving with nobody watching
        server.shutdown()
        print("MediGuide stopped", flush=True)
        # Everything is saved and stopped. Leave now: on the robot (Ubuntu 18.04), Python's own
        # clean-up of the camera and microphone threads ends in "FATAL: exception not rethrown".
        os._exit(0)


if __name__ == "__main__":
    main()
