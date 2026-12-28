# Decisions, and why

| Decision | Why | What it costs |
|---|---|---|
| **The AI suggests, normal code decides** | AI models sometimes ask two questions, repeat themselves or promise a place that does not exist. Code can check this every time. | More code and more tests |
| **Two separate emergency checks** | A phrase list is instant and works without internet. The AI understands danger said in other words. Each covers what the other misses. | Some false alarms. We accept that: a false alarm is better than a missed one. |
| **Always confirm before driving** | A wrong department wastes the time of a person who feels ill | One more question |
| **Cloud AI, not AI on the robot** | The Jetson Nano has 4 GB of memory and an old system. A good language model does not fit. | The robot needs internet |
| **Eight models in a line** | Free plans have limits, and models are sometimes busy. The next one takes over. | The small models are weaker, so the code must check more |
| **Count the usage ourselves** | Waiting for a refusal costs time in front of the patient | The counts can be wrong if someone uses the same key elsewhere |
| **MediGuide talks to navigation by simple web requests** | The conversation can be built and tested on any laptop. Navigation stays separate and unchanged. | One more step between "go" and the wheels |
| **Its own Python 3.11 in one folder** | The Jetson has Python 3.6, and the AI libraries need a newer one. ROS stays untouched, and deleting one folder removes everything. | About 400 MB |
| **The camera model runs through OpenCV** | PyTorch does not install there for Python 3.11 | The model must be converted once |
| **The camera model works at 320 pixels** | About 4 times less work than 640, and we only need people who are close | It misses people far away |
| **An iPad as face, voice and ears** | The robot has no screen or speaker, and the iPad has a good microphone | One more device to charge |
| **https with the robot's own certificate** | Browsers allow the microphone only on https, and the nurses' passwords must be protected | A warning the first time on each device |
| **Records deleted after 24 hours** | Health information should not stay longer than needed | No long-term statistics |
| **Only four departments** | They match the rooms on the robot's map. It must not promise more. | Everything else goes to Internal Medicine or to staff |
