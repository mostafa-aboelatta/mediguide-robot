#!/usr/bin/env python
"""find_serial.py - find the robot's serial devices on ANY USB port, by what they say, not by port name.

No port is fixed: the USB-serial adapters (CH340/CH9102 = 1a86, CP210x = 10c4, FTDI = 0403, ...) can be
swapped and plugged into any socket, and ttyUSB/ttyACM numbers change between boots. Every USB serial port
(/dev/ttyUSB*, /dev/ttyACM*) is checked:
    imu    BNO085 in UART-RVC mode: streams 19-byte frames (AA AA ... checksum) at 115200 baud by itself
    lidar  YDLIDAR T-mini Plus: answers "device info" (A5 90 -> A5 5A ...) at 230400, or is already scanning (AA 55)
    rev    REV Expansion Hub (motors): answers REV discovery (44 4B ...) at 460800; it only answers with the
           12 V battery on, so if nothing answers, an FTDI 0403:6015 port that is nothing else is used
           (the drive node then reports "Is 12 V power on?" itself)
Ports already open by another program are never touched. A port where a device was found last time is tried
first (~/.ros/find_serial.json), so usually only one port is opened.

Use:
    find_serial.py --list                 every USB serial port: chip, serial number, in use by, what answers
    find_serial.py imu                    print the IMU's port (exit 1 if not found)
    find_serial.py imu CMD ARGS...        find it, run CMD ARGS... _port:=<port> (launch-prefix in the launch
                                          files); stops CMD if the port disappears, so roslaunch's respawn
                                          searches again (unplugged / plugged into another socket)
"""
from __future__ import print_function

import errno
import fcntl
import glob
import json
import os
import signal
import subprocess
import sys
import time

import serial

DEVICES = ("imu", "lidar", "rev")
# USB chips usually used for each device: tried first (all other ports are still checked afterwards)
PREFER = {"imu": ("1a86:", "10c4:", "067b:", "0403:"), "lidar": ("10c4:ea60", "10c4:", "1a86:"), "rev": ("0403:6015", "0403:")}
STATE_DIR = "/tmp/find_serial"                             # claims: which running program has which port
HINTS = os.path.expanduser("~/.ros/find_serial.json")      # where each device was found last time
LOG = lambda msg: print("[find_serial] " + msg, file=sys.stderr) or sys.stderr.flush()


# ---------- the ports and their USB details ----------
def usb_info(dev):
    """USB details of /dev/ttyUSB0 etc. from sysfs: vid:pid, product, serial, usb path (socket)."""
    name = os.path.basename(os.path.realpath(dev))
    p = os.path.realpath("/sys/class/tty/%s/device" % name)
    while p != "/" and not os.path.exists(os.path.join(p, "idVendor")):
        p = os.path.dirname(p)

    def read(f):
        try:
            with open(os.path.join(p, f)) as fh:
                return fh.read().strip()
        except (IOError, OSError):
            return ""
    return {"port": "/dev/" + name, "id": "%s:%s" % (read("idVendor"), read("idProduct")),
            "product": read("product"), "serial": read("serial"), "socket": os.path.basename(p)}


def ports():
    return [usb_info(d) for d in sorted(glob.glob("/dev/ttyUSB*") + glob.glob("/dev/ttyACM*"))]


def users_of(port):
    """Programs that have the port open right now (pid, name)."""
    real = os.path.realpath(port)
    found = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        try:
            for fd in os.listdir("/proc/%s/fd" % pid):
                if os.readlink("/proc/%s/fd/%s" % (pid, fd)) == real:
                    with open("/proc/%s/comm" % pid) as fh:
                        found.append((int(pid), fh.read().strip()))
                    break
        except (IOError, OSError):
            continue
    return found


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError as e:
        return e.errno == errno.EPERM


def claims():
    """{port: (device, pid)} for ports another running find_serial (and its program) holds."""
    out = {}
    for f in glob.glob(os.path.join(STATE_DIR, "*.json")):
        try:
            c = json.load(open(f))
            if c["pid"] != os.getpid() and alive(c["pid"]):
                out[c["port"]] = (c["device"], c["pid"])
        except (IOError, OSError, ValueError, KeyError):
            pass
    return out


# ---------- recognising a device ----------
def read_for(s, seconds):
    data, end = bytearray(), time.time() + seconds
    while time.time() < end:
        data += bytearray(s.read(256))
    return data


def is_imu(port):
    """BNO085 UART-RVC: AA AA, 16 bytes, checksum (sum of the 16 bytes); 100 frames a second, sent unasked."""
    with serial.Serial(port, 115200, timeout=0.05) as s:
        s.reset_input_buffer()
        d = read_for(s, 0.4)
    good = sum(1 for i in range(len(d) - 18)
               if d[i] == 0xAA and d[i + 1] == 0xAA and sum(d[i + 2:i + 18]) & 0xFF == d[i + 18])
    return good >= 3


def is_lidar(port):
    """YDLIDAR (triangle protocol): already scanning (AA 55 packets), or answers device info A5 90 with A5 5A."""
    with serial.Serial(port, 230400, timeout=0.05) as s:
        s.reset_input_buffer()
        d = read_for(s, 0.25)
        if d.count(b"\xaa\x55") >= 3:
            return True
        s.write(b"\xa5\x65")             # stop scanning (in case), then ask for the device info
        time.sleep(0.05)
        s.reset_input_buffer()
        s.write(b"\xa5\x90")
        return b"\xa5\x5a" in read_for(s, 0.4)


def is_rev(port):
    """REV Expansion Hub: discovery packet (librhsp: 44 4B len dest=FF src=00 msg ref type=7F0F sum) -> 44 4B reply."""
    pkt = bytearray([0x44, 0x4B, 11, 0, 0xFF, 0x00, 1, 0, 0x0F, 0x7F])
    pkt.append(sum(pkt) & 0xFF)
    with serial.Serial(port, 460800, timeout=0.05) as s:
        s.reset_input_buffer()
        s.write(bytes(pkt))
        return b"\x44\x4b" in read_for(s, 0.6)


CHECK = {"imu": is_imu, "lidar": is_lidar, "rev": is_rev}


def safe(check, port):
    try:
        return check(port)
    except (serial.SerialException, OSError, IOError) as e:
        LOG("could not check %s: %s" % (port, e))
        return False


# ---------- finding one device ----------
def load_hints():
    try:
        return json.load(open(HINTS))
    except (IOError, OSError, ValueError):
        return {}


def save_hint(device, info):
    h = load_hints()
    h[device] = {"id": info["id"], "serial": info["serial"], "socket": info["socket"]}
    try:
        if not os.path.isdir(os.path.dirname(HINTS)):
            os.makedirs(os.path.dirname(HINTS))
        tmp = HINTS + ".tmp"
        json.dump(h, open(tmp, "w"), indent=1)
        os.rename(tmp, HINTS)
    except (IOError, OSError):
        pass


def order(device, candidates):
    """Last time's adapter first, then the usual chips for this device, then everything else."""
    hint = load_hints().get(device, {})

    def rank(i):
        if hint and i["id"] == hint.get("id") and (i["serial"] == hint.get("serial") or i["socket"] == hint.get("socket")):
            return 0
        for n, pre in enumerate(PREFER[device]):
            if i["id"].startswith(pre):
                return 1 + n
        return 10
    return sorted(candidates, key=rank)


def find(device):
    """The port of the device, or None. Skips ports in use or claimed by another device's program."""
    held = claims()
    free = []
    for i in ports():
        if i["port"] in held:
            continue
        busy = users_of(i["port"])
        if busy:
            LOG("%s skipped: in use by %s" % (i["port"], ", ".join("%s (%d)" % (n, p) for p, n in busy)))
            continue
        free.append(i)
    for i in order(device, free):
        if safe(CHECK[device], i["port"]):
            return i
    # nothing answered: the usual chip, if that port is nothing else (REV hub without 12 V does not answer;
    # the driver then says what is wrong itself)
    usual = {"rev": ("0403:6015", (is_imu, is_lidar)), "lidar": ("10c4:ea60", (is_imu, is_rev))}.get(device)
    if usual:
        for i in order(device, free):
            if i["id"] == usual[0] and not any(safe(c, i["port"]) for c in usual[1]):
                LOG("nothing answered as %s; using the %s port %s" % (device, usual[0], i["port"]))
                return i
    return None


def claim(device, info):
    if not os.path.isdir(STATE_DIR):
        os.makedirs(STATE_DIR)
    json.dump({"device": device, "port": info["port"], "pid": os.getpid()},
              open(os.path.join(STATE_DIR, device + ".json"), "w"))


def locked(fn, *args):
    """One search at a time (roslaunch starts all drivers together)."""
    if not os.path.isdir(STATE_DIR):
        os.makedirs(STATE_DIR)
    with open(os.path.join(STATE_DIR, "lock"), "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            return fn(*args)
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def describe(i):
    return "%s (%s %s%s, USB socket %s)" % (i["port"], i["id"], i["product"] or "?",
                                             " #" + i["serial"] if i["serial"] else "", i["socket"])


# ---------- run a driver on the port found ----------
def run(device, cmd):
    def search():
        info = find(device)
        if info:
            claim(device, info)
        return info
    info = locked(search)
    if not info:
        seen = ports()
        LOG("%s NOT FOUND on any USB serial port. Ports seen: %s. Trying again in 5 s." % (
            device, "; ".join(describe(i) for i in seen) or "none"))
        time.sleep(5)
        return 1
    LOG("%s found on %s" % (device, describe(info)))
    save_hint(device, info)
    child = subprocess.Popen(cmd + ["_port:=" + info["port"]])
    # roslaunch stops a node by signalling its whole process group (this script and the driver). A signal
    # sent to this script alone is passed on to the driver if it is still running a second later.
    got = []
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda signum, frame: got.append((signum, time.time())))
    while child.poll() is None:
        time.sleep(0.2)
        if got and time.time() - got[0][1] > 1.0 and child.poll() is None:
            try:
                child.send_signal(got.pop(0)[0])
            except OSError:
                pass
        if child.poll() is None and not os.path.exists(info["port"]):
            LOG("%s disappeared (%s unplugged?): stopping the driver so it is searched for again" % (info["port"], device))
            child.send_signal(signal.SIGINT)
            for _ in range(30):
                if child.poll() is not None:
                    break
                time.sleep(0.1)
            if child.poll() is None:
                child.kill()
    try:
        os.remove(os.path.join(STATE_DIR, device + ".json"))
    except OSError:
        pass
    return child.wait() or 0


def list_all():
    held = claims()
    print("%-14s %-10s %-34s %-12s %s" % ("port", "usb id", "product", "socket", "what it is"))
    for i in ports():
        busy = users_of(i["port"])
        if i["port"] in held:
            what = "%s (held by find_serial %d)" % held[i["port"]]
        elif busy:
            what = "in use by " + ", ".join("%s (%d)" % (n, p) for p, n in busy)
        else:
            what = next((d for d in DEVICES if locked(safe, CHECK[d], i["port"])), "nothing answered")
        print("%-14s %-10s %-34s %-12s %s" % (i["port"], i["id"], (i["product"] + (" #" + i["serial"] if i["serial"] else ""))[:34],
                                              i["socket"], what))


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a or a[0] in ("-h", "--help"):
        print(__doc__)
        sys.exit(0)
    if a[0] == "--list":
        list_all()
        sys.exit(0)
    if a[0] not in DEVICES:
        sys.exit("unknown device %s (one of %s)" % (a[0], ", ".join(DEVICES)))
    if len(a) == 1:
        found = locked(find, a[0])
        if found:
            print(found["port"])
        sys.exit(0 if found else 1)
    sys.exit(run(a[0], a[1:]))
