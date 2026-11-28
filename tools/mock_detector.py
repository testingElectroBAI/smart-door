#!/usr/bin/env python3
"""Fake detector: scripted person/dog/cat scenarios -> same wire protocol as the C++ binary."""
import io, math, os, random, socket, struct, sys, time
from PIL import Image, ImageDraw

SOCK = os.environ.get("YOLO_SOCK", "/tmp/yolo_frames.sock")
FPS = 15
FLAKY = "--flaky" in sys.argv       # randomly drop detections to test hysteresis
HDR = struct.Struct("<IBBHII"); ENT = struct.Struct("<BB"); MAGIC = 0x414C4F59
NAMES = ["person", "dog", "cat"]
COLORS = [(255, 80, 80), (80, 200, 255), (255, 200, 80)]
# (seconds, [(alert_id, conf_pct), ...])
SCENARIO = [(4, []), (7, [(0, 88)]), (6, [(0, 91), (1, 76)]), (3, []), (5, [(2, 64)]), (4, [])]


def make_jpeg(t, dets, fid):
    im = Image.new("RGB", (640, 480), (18, 24, 32))
    d = ImageDraw.Draw(im)
    for x in range(0, 640, 40):
        d.line([(x, 0), (x, 480)], fill=(26, 34, 44))
    for y in range(0, 480, 40):
        d.line([(0, y), (640, y)], fill=(26, 34, 44))
    for i, (aid, conf) in enumerate(dets):
        cx = 320 + 200 * math.sin(t * 0.8 + i * 2)
        x0, y0 = cx - 70, 140 + i * 30
        d.rectangle([x0, y0, x0 + 140, y0 + 220], outline=COLORS[aid], width=3)
        d.text((x0 + 4, y0 + 4), f"{NAMES[aid]} {conf}%", fill=COLORS[aid])
    d.text((10, 10), f"MOCK CAMERA  frame={fid}  {time.strftime('%H:%M:%S')}", fill=(200, 210, 220))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=70)
    return buf.getvalue()


def connect():
    while True:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        try:
            s.connect(SOCK)
            print("connected", flush=True)
            return s
        except OSError:
            s.close()
            time.sleep(1)


def main():
    s, fid = connect(), 0
    while True:
        for secs, dets in SCENARIO:
            end = time.time() + secs
            while time.time() < end:
                t0 = time.time()
                cur = [d for d in dets if not (FLAKY and random.random() < 0.15)]
                jpeg = make_jpeg(t0, cur, fid)
                pkt = (HDR.pack(MAGIC, 1, len(cur), sum(1 << a for a, _ in cur), len(jpeg), fid)
                       + b"".join(ENT.pack(a, c) for a, c in cur) + jpeg)
                try:
                    s.send(pkt)
                except OSError:
                    s = connect()
                fid += 1
                time.sleep(max(0, 1 / FPS - (time.time() - t0)))


if __name__ == "__main__":
    main()
