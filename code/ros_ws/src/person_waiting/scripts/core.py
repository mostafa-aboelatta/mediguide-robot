import math


class DwellDetector:
    def __init__(self, stand_seconds=3.0, move_px=40, cooldown_seconds=10.0):
        self.stand_seconds = stand_seconds
        self.move_px = move_px
        self.cooldown_seconds = cooldown_seconds
        self.anchor = None
        self.anchor_time = None
        self.last_trigger = -1e9

    def update(self, people, now):
        best = None
        for box, is_near in people:
            if not is_near:
                continue
            area = (box[2] - box[0]) * (box[3] - box[1])
            if best is None or area > best[1]:
                best = (box, area)

        if best is None:
            self.anchor = None
            self.anchor_time = None
            return False, None

        box = best[0]
        cx = (box[0] + box[2]) / 2.0
        cy = (box[1] + box[3]) / 2.0

        if self.anchor is None or math.hypot(cx - self.anchor[0], cy - self.anchor[1]) > self.move_px:
            self.anchor = (cx, cy)
            self.anchor_time = now
            return False, box

        stood_long_enough = (now - self.anchor_time) >= self.stand_seconds
        cooldown_over = (now - self.last_trigger) >= self.cooldown_seconds

        if stood_long_enough and cooldown_over:
            self.last_trigger = now
            return True, box

        return False, box