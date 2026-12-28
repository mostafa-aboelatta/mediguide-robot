# Hardware

| Part | What we use |
|---|---|
| Computer | NVIDIA Jetson Nano Developer Kit, 4 GB, JetPack 4.6.6, Ubuntu 18.04 |
| Motor controller | REV Expansion Hub, 460800 baud over USB |
| Motors | 2 REV HD Hex motors with 98.74:1 gearboxes |
| Wheels | 90 mm, 300 mm apart, plus omni wheels |
| Laser scanner (lidar) | YDLIDAR T-mini Plus, 10 turns a second |
| Direction sensor (IMU) | Adafruit BNO085, 100 readings a second |
| Camera | Logitech C270, used to see who is waiting |
| Screen, voice and microphone | iPad with the face page |
| Wi-Fi | Small USB stick (Realtek RTL8188FTV). It is weak. |
| Battery | REV 12 V Slim NiMH |
| Frame | Aluminium profiles, chain drive, plates of 32 x 41 cm |

## How it is connected

```mermaid
flowchart LR
    B[12 V battery] --> H[REV Expansion Hub] --> M1[Left motor]
    H --> M2[Right motor]
    M1 -. wheel counts .-> H
    M2 -. wheel counts .-> H
    H -- USB --> J[Jetson Nano]
    L[Lidar] -- USB --> J
    I[IMU] -- USB --> J
    C[Camera] -- USB --> J
    W[Wi-Fi stick] -- USB --> J
    W <-. Wi-Fi .-> P[iPad face page]
    W <-. Wi-Fi .-> N[Nurses' computer]
```

USB port numbers can change at each start. `code/usb_ports/find_serial.py` listens to every port and recognises
each device by what it says, so any cable can go in any port.

## Limits of the robot

| | |
|---|---|
| Top speed | 0.20 m/s in navigation |
| Stops by itself | 0.35 s after the last hand-drive command, 0.5 s in the motor program |
| The lidar sees | One flat plane at its own height. It misses things above and below it. |

## Photos

| | |
|---|---|
| ![Drive base with two motors and the battery](images/drive-base.jpg) | ![Electronics plate with the REV hub and the Jetson](images/electronics.jpg) |
| Drive base: motors, chain and battery | Electronics plate: REV hub and Jetson |
| ![The lidar on its stand](images/lidar.jpg) | ![Logitech C270 camera](images/camera.jpg) |
| Lidar | Camera |
