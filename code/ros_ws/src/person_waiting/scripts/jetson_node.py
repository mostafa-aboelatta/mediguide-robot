#!/usr/bin/env python3
import rospy
import numpy as np
from sensor_msgs.msg import Image
from std_msgs.msg import Bool
import jetson.inference
import jetson.utils
from core import DwellDetector

PERSON_CLASS_ID = 1

net = None
dwell = None
near_mm = 1500.0
depth_mm = None
pub = None


def depth_cb(msg):
    global depth_mm
    if msg.encoding == '32FC1':
        arr = np.frombuffer(msg.data, dtype=np.float32).reshape(msg.height, msg.width)
        depth_mm = arr * 1000.0
    else:
        depth_mm = np.frombuffer(msg.data, dtype=np.uint16).reshape(msg.height, msg.width)


def distance_mm(box, fw, fh):
    if depth_mm is None:
        return None
    dh, dw = depth_mm.shape
    cx = int((box[0] + box[2]) / 2 * dw / fw)
    cy = int((box[1] + box[3]) / 2 * dh / fh)
    patch = depth_mm[max(cy - 10, 0):cy + 10, max(cx - 10, 0):cx + 10]
    valid = patch[patch > 0]
    if valid.size == 0:
        return None
    return float(np.median(valid))


def rgb_cb(msg):
    if msg.encoding not in ('rgb8', 'bgr8'):
        rospy.logwarn_throttle(5, 'Unsupported RGB encoding: %s' % msg.encoding)
        return

    frame = np.frombuffer(msg.data, dtype=np.uint8).reshape(msg.height, msg.width, 3)
    if msg.encoding == 'bgr8':
        frame = frame[:, :, ::-1]
    frame = frame.copy()

    cuda_img = jetson.utils.cudaFromNumpy(frame)
    dets = net.Detect(cuda_img, msg.width, msg.height, 'none')

    people = []
    dists = []
    for d in dets:
        if d.ClassID != PERSON_CLASS_ID:
            continue
        box = (d.Left, d.Top, d.Right, d.Bottom)
        dist = distance_mm(box, msg.width, msg.height)
        dists.append(dist)
        people.append((box, dist is not None and dist < near_mm))

    waiting, _ = dwell.update(people, rospy.get_time())
    rospy.loginfo_throttle(2, 'people=%d distances_mm=%s waiting=%s' % (len(people), dists, waiting))
    pub.publish(Bool(data=waiting))


if __name__ == '__main__':
    rospy.init_node('person_waiting_node')

    rgb_topic = rospy.get_param('~rgb_topic', '/camera/rgb/image_raw')
    depth_topic = rospy.get_param('~depth_topic', '/camera/depth/image_raw')
    near_mm = rospy.get_param('~near_mm', 1500.0)
    stand_seconds = rospy.get_param('~stand_seconds', 3.0)
    move_px = rospy.get_param('~move_px', 40)
    cooldown = rospy.get_param('~cooldown', 10.0)

    dwell = DwellDetector(stand_seconds=stand_seconds, move_px=move_px, cooldown_seconds=cooldown)
    net = jetson.inference.detectNet('ssd-mobilenet-v2', threshold=0.5)
    pub = rospy.Publisher('/person_waiting', Bool, queue_size=1)

    rospy.Subscriber(depth_topic, Image, depth_cb, queue_size=1, buff_size=2**24)
    rospy.Subscriber(rgb_topic, Image, rgb_cb, queue_size=1, buff_size=2**24)
    rospy.spin()