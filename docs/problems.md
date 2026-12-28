# Problems we met, and how we fixed them

| Problem | Cause | Fix | Result |
|---|---|---|---|
| **The robot kept rolling after we let go of the button** (while mapping) | The Jetson ran in 5 W mode with 2 of 4 cores. The motor hub's USB adapter answered only every 16 ms. The page sent a new command every 100 ms without waiting, so old ones queued up. | Full power, 1 ms USB delay, and only one command on its way at a time | The motor program's processor use fell from 86-90% to 39-46% of a core, measured on the robot. |
| **The wheels counted turns too large** (about 1.23 times) | Wheels slip when the robot turns | Combine the wheels with the IMU (EKF), and trust the IMU for direction | In a spin test: wheels 85.9°, lidar 69.8°, IMU 70.7° |
| **USB devices changed places after a restart** | Linux gives port numbers in the order devices answer | `find_serial.py` recognises each device by what it says | Any cable works in any port |
| **PyTorch does not run on the Jetson** with our Python | Old system (Ubuntu 18.04) | The same YOLO model, converted to ONNX, through OpenCV | People are detected on the robot itself |
| **AI refused requests** | Free plans limit requests per minute and per day | Count the usage, skip a full model early, and use eight models | A visit goes on when one model is full |
| **AI answers were slow** (4 to 8 s) | The first model was busy and sometimes failed with error 503 | Another model first, at most 6 s for each | About 1.5 s for an answer in the log |
| **Up to 9 s of silence on arrival** | The sentence was turned into speech only after the drive | Prepare it during the drive | It speaks when it arrives |
| **People did not know when to speak** | No clear sign | A "speak now" banner, and a face that shows talking, listening and thinking | |
| **18 s of recording for 6 words** | Noise kept the microphone open | Measure how loud the speaker is, and ignore coughs and short noises | |
| **"I don't have chest pain" raised an alarm** | The phrase list looked only for the words | Look for "no", "don't" and similar words before the phrase | Tested with several sentences |
| **The talk went in circles:** "I'll take you to..., okay?" again and again | An unclear answer brought the same question back | Say it in other words, then call a person after a few tries | |
| **The robot offered tours and places it does not know** | The AI wanted to be helpful | The code checks every place against the map | It says honestly what it can do |
| **Weak Wi-Fi** | A tiny USB stick | A keep-alive tool that reconnects and resets the stick | It reconnects by itself |
| **The camera view lagged** | Pictures were requested faster than the Wi-Fi could carry them | Smaller pictures, and the next one only after the last arrived | |
| **A camera token appeared in the start-up text** | A full address was printed | Hide it, and replace the token the same day | The version with that camera stream was later dropped |
| **The nurses' passwords could cross the Wi-Fi readable** | Plain http | https, and only salted hashes are stored | |

## What we tried and dropped

**MediGuide on the laptop, robot as camera only**. The idea was better internet through the
laptop. We went back: one computer on the robot is simpler and needs no laptop beside it.

## Still open

- A small speaker and screen of its own, so it does not need the iPad
- A better Wi-Fi card
- MediGuide does not start by itself when the robot is switched on
- The robot's outline for navigation is an estimate, not measured
- It speaks and understands English only
