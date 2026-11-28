#!/usr/bin/env python3
"""Fake yolov5_demo_a733: sends frames + alert metadata over the real socket
protocol, so you can test server/stream_server.py end-to-end with no NPU,
no camera, and no cross-compiled binary.

Needs Linux (or WSL) — AF_UNIX SOCK_SEQPACKET isn't available on macOS or
native Windows.

Usage:
    python3 server/stream_server.py &
    python3 tools/mock_producer.py --fps 15
    # open http://localhost:8090/
"""
import argparse
import io
import os
import socket
import struct
import sys
import time

IDS = {"person": 0, "dog": 1, "cat": 2}

# (start_s, end_s, {class: (count, conf%)}) — loops every 24 s
TIMELINE = [
    (0, 3,   {}),
    (3, 9,   {"person": (1, 87)}),
    (9, 12,  {}),
    (12, 18, {"dog": (1, 72), "person": (2, 64)}),
    (18, 21, {"cat": (1, 58)}),
    (21, 24, {}),
]
PERIOD = 24


def pack(jpeg, alerts):
    ents = b"".join(struct.pack("<BBB", IDS[k], c, conf) for k, (c, conf) in alerts.items())
    return struct.pack("<2sBBI", b"YF", 1, len(alerts), len(jpeg)) + ents + jpeg


def make_renderer(image_path):
    if image_path:
        data = open(image_path, "rb").read()
        return lambda i, alerts: data
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        sys.exit("Install Pillow (pip install pillow) or pass --image some.jpg")

    def render(i, alerts):
        im = Image.new("RGB", (640, 480), (24, 28, 36))
        d = ImageDraw.Draw(im)
        x = 60 + (i * 6) % 520
        d.ellipse((x, 200, x + 60, 260), outline=(90, 200, 120), width=3)   # moving blob
        d.text((12, 10), "MOCK CAM  frame %d" % i, fill=(220, 220, 220))
        for row, (k, (c, conf)) in enumerate(alerts.items()):
            d.rectangle((300, 120 + row * 90, 500, 200 + row * 90), outline=(255, 80, 80), width=3)
            d.text((304, 124 + row * 90), "%s %d%%" % (k, conf), fill=(255, 255, 255))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=80)
        return buf.getvalue()
    return render


def connect(path):
    while True:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        try:
            s.connect(path)
            print("connected to", path)
            return s
        except OSError:
            s.close()
            print("waiting for server…")
            time.sleep(1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sock", default=os.environ.get("YOLO_SOCK", "/tmp/yolo_frames.sock"))
    ap.add_argument("--fps", type=float, default=15)
    ap.add_argument("--image", help="use this JPEG instead of rendering (no Pillow needed)")
    a = ap.parse_args()

    render = make_renderer(a.image)
    s = connect(a.sock)
    t0, i = time.monotonic(), 0
    while True:
        t = (time.monotonic() - t0) % PERIOD
        alerts = next(al for lo, hi, al in TIMELINE if lo <= t < hi)
        try:
            s.send(pack(render(i, alerts), alerts), socket.MSG_DONTWAIT)
        except BlockingIOError:
            pass                                   # same drop-frame behaviour as FrameSink
        except (BrokenPipeError, ConnectionResetError):
            s.close()
            s = connect(a.sock)
        i += 1
        time.sleep(1.0 / a.fps)


if __name__ == "__main__":
    main()
