# Set-up

## A. On a laptop, without the robot

You need Python 3.11 and a free Gemini key from <https://aistudio.google.com/apikey>.

```powershell
cd code
python -m pip install -r services/agent/requirements.txt
copy .env.example .env
```

Open `.env` and fill in `GEMINI_API_KEY`. Leave `ROBOT_URL` **empty**: then all drives are pretend.

> With `ROBOT_URL` filled in, the robot **really drives**.

| Try | Command, from `code/services/agent` |
|---|---|
| Talk by typing | `python chat.py` |
| The window with voice | `python mediguide_demo.py`, then press F2 |
| The robot's face in a browser, no camera | `$env:CAMERA='off'; python mediguide_robot.py`, then open <http://localhost:8090/> |
| The nurses' page | `python ../dashboard/server.py`, then open <http://127.0.0.1:8765/> |
| Test the microphone | `python listen.py` |

**Nurses:** `python code/services/dashboard/nurses.py add Mona` asks for a password and saves only a hash.

**Camera on a laptop:** also install `ultralytics` and `opencv-python`, then run `python mediguide_camera.py`.

## B. On the robot

This needs a Jetson with ROS and a navigation page that answers the requests in
`code/services/agent/navigation.py`. That page is not in this repository.

1. On the laptop, put the robot's address in `.env`: `ROBOT_URL=http://<robot>:8080`
2. Copy the program to the robot, from `code/`:

   ```powershell
   python robot/deploy.py
   ```

3. The first time only, on the robot. It downloads about 400 MB into `~/mediguide` and does not touch ROS or
   the system's Python:

   ```bash
   bash ~/mediguide/robot/setup_env.sh
   ```

4. Start and stop, on the robot:

   ```bash
   bash ~/mediguide/robot/start.sh
   bash ~/mediguide/robot/stop.sh
   ```

5. Open `https://<robot>:8090/` on the iPad and turn the speaker on. The first time, the browser warns about the
   robot's own certificate: choose Advanced, then Proceed.
6. Open `https://<robot>:8765/` on the nurses' computer.

**Rooms:** on the control page, name the four rooms exactly Cardiology, Orthopedics, Internal Medicine and
Pediatrics. Check without driving: `python navigation.py`.

**Only a test, robot stays still:** `ROBOT_URL= bash ~/mediguide/robot/start.sh`

**The camera model** is made once on a laptop, with `ultralytics` and `onnx` installed:

```powershell
python -c "from ultralytics import YOLO; YOLO('yolov8n.pt').export(format='onnx', imgsz=320, opset=12, simplify=False)"
```

Move the new `yolov8n.onnx` to `code/robot/models/yolov8n-320.onnx`, then run `deploy.py` again. PyTorch does not run
there with our Python, so the robot uses the same model through OpenCV.

**The motor hub answers slowly?** Copy `code/usb_ports/99-usb-serial-low-latency.rules` to `/etc/udev/rules.d/` on the
robot. It lowers the USB delay from 16 ms to 1 ms.

## C. After a change

1. Run the tests ([testing.md](testing.md)).
2. `python robot/deploy.py`, then stop and start on the robot. Check that no drive is running first.
