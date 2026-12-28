# Credits

MediGuide was built by a team of five:

- Seif Soliman
- Jaida Sherif
- Malak Bokl
- Mustafa Aboelatta
- Karim Magdy

**Supervised by** Eng. Kareem Yousri.

## Where the code came from

- The first project structure, the first version of the conversation, and the first demo from camera to chat to
  driving: Karim Magdy.
- The person detector (`code/ros_ws/src/person_waiting`), under the MIT licence: Seif Soliman.
- The conversation, safety checks, voice, face page, nurses' page, records and most of the tests: Mustafa Aboelatta.

This list is only about the code in this repository. The mechanical build, wiring, mapping, testing and design are
team work that a code history does not show.

## Software from others

| Software | Used for | Licence |
|---|---|---|
| Ultralytics YOLOv8 | Finding people in the camera picture | AGPL-3.0 |
| ROS 1 Melodic, `move_base`, `amcl`, `gmapping`, `robot_localization` | Driving, mapping, position | Open source, see each package |
| LangGraph | The steps of the conversation | MIT |
| OpenCV | Running the camera model on the robot | Apache-2.0 |
| gTTS | The robot's voice | MIT |
