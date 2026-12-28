#!/bin/bash
# Stop MediGuide on the robot, and the nurses' station page. If the robot is driving a patient,
# the drive is cancelled.
PROGRAM="$HOME/mediguide/services/agent/mediguide_robot.py"
NURSES="$HOME/mediguide/services/dashboard/server.py"
pkill -TERM -f "$NURSES" && echo "Nurses' station stopped"
if ! pgrep -f "$PROGRAM" > /dev/null; then
    echo "MediGuide is not running"
    exit 0
fi
pkill -TERM -f "$PROGRAM"
for i in $(seq 1 20); do
    pgrep -f "$PROGRAM" > /dev/null || { echo "MediGuide stopped"; exit 0; }
    sleep 0.5
done
pkill -KILL -f "$PROGRAM" && echo "MediGuide did not stop by itself: ended it"
