#!/bin/bash
# Start MediGuide on the robot, in the background, with the nurses' station page. Stop both with stop.sh.
# Their output goes to ~/mediguide/mediguide.log and nurses.log (the run before: *.old.log).
H="$HOME/mediguide"
PROGRAM="$H/services/agent/mediguide_robot.py"
NURSES="$H/services/dashboard/server.py"
IP=$(ip -4 -o addr show dev wlan0 2>/dev/null | awk '{print $4}' | cut -d/ -f1)   # the Wi-Fi address: what the iPad uses
[ -n "$IP" ] || IP=$(hostname -I | awk '{print $1}')

# Both pages are https with the robot's own certificate (made once, kept in ~/mediguide; each device
# warns once about it): browsers allow the microphone only on https (the face, 8090), and the nurses'
# passwords (8765) must not cross the Wi-Fi in plain text.
export PAGE_CERT="$H/page_cert.pem" PAGE_KEY="$H/page_key.pem"
if [ ! -s "$PAGE_CERT" ] || [ ! -s "$PAGE_KEY" ]; then
    (umask 077; openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -subj "/CN=MediGuide robot" \
        -keyout "$PAGE_KEY" -out "$PAGE_CERT" > /dev/null 2>&1) || echo "(no certificate: no microphone on the page, no https)"
fi

# The nurses' station (emergency alerts, check-ins): open to the robot's Wi-Fi on port 8765.
# The nurses who may accept emergencies: .venv/bin/python services/dashboard/nurses.py add NAME
if ! pgrep -f "$NURSES" > /dev/null; then
    [ -f "$H/nurses.log" ] && mv "$H/nurses.log" "$H/nurses.old.log"
    (cd "$H/services/dashboard" && DASHBOARD_HOST=0.0.0.0 DASHBOARD_PORT="${DASHBOARD_PORT:-8765}" PYTHONUNBUFFERED=1 \
        nohup nice -n 10 "$H/.venv/bin/python" "$NURSES" < /dev/null > "$H/nurses.log" 2>&1 &)
    echo "Nurses' station: https://$IP:${DASHBOARD_PORT:-8765}/"
fi

if pgrep -f "$PROGRAM" > /dev/null; then
    echo "MediGuide is already running (stop it with: bash $H/robot/stop.sh)"
    exit 0
fi

export ROBOT_URL="${ROBOT_URL-http://localhost:8080}"      # this robot's own web server drives it (ROBOT_URL= : pretend drives)
export SPEAKER="${SPEAKER:-web}"                            # the page (the laptop next to the robot) plays the voice
export MICROPHONE="${MICROPHONE:-web}"                      # ... and its microphone hears the answers (local: MIC_NAME)
export CAMERA="${CAMERA:-0}"                                # /dev/video0, the Logitech C270
export MIC_NAME="${MIC_NAME:-0x46d:0x825}"                  # MICROPHONE=local: the microphone inside that camera
export PERSON_MODEL="${PERSON_MODEL:-$H/robot/models/yolov8n-320.onnx}"
export PYTHONUNBUFFERED=1

[ -f "$H/mediguide.log" ] && mv "$H/mediguide.log" "$H/mediguide.old.log"
cd "$H/services/agent"
# nice: navigation and driving come first when the processor is busy
nohup nice -n 10 "$H/.venv/bin/python" "$PROGRAM" < /dev/null > "$H/mediguide.log" 2>&1 &
sleep 4
tail -n 3 "$H/mediguide.log"
echo "MediGuide (the iPad on the robot): https://$IP:8090/   (the first time: Advanced, then Proceed)"
