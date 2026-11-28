# Deployment & Test Runbook

Every command below, in order, from a clean checkout to a working alert on
the dashboard. Each step says what you should see before moving to the next
one — if it doesn't match, stop there and check the matching row in
`README.md`'s Troubleshooting table.

---

## Step 0 — Prerequisites

**Build machine (x86_64 Linux):**
- The Allwinner/Radxa cross toolchain for the A733, sourced into your shell
  (per Radxa's SDK docs — this repo doesn't ship or reproduce that toolchain).
- `awnpu_model_zoo` checked out somewhere, with its `examples/yolov5` example
  already buildable stock (build it once, unmodified, to confirm the
  toolchain works, before applying anything from this repo).
- `python3`, `zip`/`unzip`, `ssh`, `scp`, `git`.

**Radxa Cubie A7Z board:**
- Flashed with the board's Linux image, on the same network as your build
  machine, reachable over SSH.
- A `/dev/video0` webcam attached.
- `python3` >= 3.8 present (check: `python3 --version`).

**Check:**
```bash
ssh radxa@<board-ip> 'python3 --version && ls /dev/video0'
```
Expect a Python 3.8+ version string and no "No such file" error.

---

## Step 1 — Get the repo

```bash
unzip a733-npu-yolov5-mjpeg.zip -d a733-npu-yolov5-mjpeg
cd a733-npu-yolov5-mjpeg
chmod +x scripts/*.sh patches/apply_patch.sh tools/mock_producer.py
```

**Check:**
```bash
find . -maxdepth 2 -type f | sort
```
Expect to see `src/alert_meta.h`, `src/stream_out.h`, `server/stream_server.py`,
`patches/apply_patch.sh`, `scripts/deploy.sh`, `scripts/run_board.sh`,
`tools/mock_producer.py`, `docs/PROTOCOL.md`, `README.md`.

---

## Step 2 — Test the software stack with no hardware (do this first)

Validate the server + protocol + dashboard entirely on your dev machine
before touching the board — it isolates "is my code right" from "is my
board/camera/NPU set up right."

```bash
python3 -m pip install flask pillow --break-system-packages   # pillow optional
python3 server/stream_server.py &
python3 tools/mock_producer.py --fps 15
```

Open `http://localhost:8090/` in a browser.

**Check:** over a 24-second loop you should see, in order:
1. Green "ALL CLEAR" pill.
2. ~3s in: red flashing video border, a "Person at the door" card slides
   into the sidebar, a matching red log line appears.
3. ~9s in: the card fades out, a green "cleared" log line appears about 2s
   later.
4. ~12s in: amber dog card **and** red person card both showing, person
   count reads "×2".
5. ~18s in: amber cat card. Everything clears again by ~23s.

Kill the mock producer (`Ctrl+C` or `pkill -f mock_producer.py`) mid-alert —
the dashboard should force-clear every active card and log "detector
offline" within about a second.

If this step doesn't work, nothing below it will either — fix it here first.
Stop the local server before continuing: `pkill -f stream_server.py`.

---

## Step 3 — Patch the vendor example

```bash
export ZOO_EXAMPLE=<path-to-zoo>/examples/yolov5
patches/apply_patch.sh "$ZOO_EXAMPLE"
```

**Check the script's own output.** It tells you one of three outcomes:
- `already hooked, nothing to do` — safe to re-run any time.
- `inserted best-effort hook + reminder comment` — open the file it names,
  follow the comment, and wire `alert::Meta` into the detection loop per
  `patches/HOOK_SNIPPET.cpp` (usually 1–2 lines inside an existing loop).
- `WARNING: could not find the imwrite(...) marker` — your vendor source
  doesn't match the pattern this script looks for. Apply
  `patches/HOOK_SNIPPET.cpp` by hand instead; it's the same 3-line change
  regardless.

Either way, **manually confirm** before building:
```bash
grep -n 'alert_meta.h\|g_sink.push(jpeg, meta)' "$(find "$ZOO_EXAMPLE" -iname yolov5_post.cpp | head -1)"
```
Expect two matches: the include, and the push call.

---

## Step 4 — Build

```bash
make -C "$ZOO_EXAMPLE/build" -j"$(nproc)"
```

**Check:**
```bash
find "$ZOO_EXAMPLE" -name yolov5_demo_a733 -type f
```
Expect one path. If the build fails on `alert_meta.h: No such file`, Step 3's
header copy didn't land — re-run `patches/apply_patch.sh`.

(`scripts/deploy.sh` runs Steps 3–5 together — use it directly once you've
confirmed each step works standalone, or the first time to save typing.)

---

## Step 5 — Ship to the board

```bash
BIN="$(find "$ZOO_EXAMPLE" -name yolov5_demo_a733 -type f | head -1)"
ssh radxa@<board-ip> 'mkdir -p ~/deploy'
scp "$BIN" server/stream_server.py scripts/run_board.sh radxa@<board-ip>:~/deploy/
ssh radxa@<board-ip> 'chmod +x ~/deploy/run_board.sh ~/deploy/yolov5_demo_a733'
```

Also copy, **once**, whatever the zoo's deploy step normally requires:
the `.nb` model file and the NPU shared libraries, into `~/deploy` on the
board (these come from the zoo's own build/deploy output, not from this repo).

**Check:**
```bash
ssh radxa@<board-ip> 'ls -la ~/deploy'
```
Expect `yolov5_demo_a733`, `stream_server.py`, `run_board.sh`, a `.nb` file,
and the NPU `.so` libraries all present.

---

## Step 6 — First run on the board

```bash
ssh radxa@<board-ip> 'sudo apt install -y python3-flask'   # first time only
ssh radxa@<board-ip>
cd ~/deploy && ./run_board.sh
```

**Check the terminal output**, in order:
```
[ingest] listening on /tmp/yolo_frames.sock
 * Serving Flask app 'stream_server'
[ingest] producer connected
```
The third line only appears once `yolov5_demo_a733` successfully connects —
if it's missing, the detector isn't reaching the socket (wrong `YOLO_SOCK`,
or the binary crashed — scroll up for its own error output).

From your browser: `http://<board-ip>:8090/`. Expect a live, moving camera
feed within a few seconds.

---

## Step 7 — Trigger and verify a real alert

Walk into the camera's frame.

**Check:**
- Within ~2 frames of a confident detection, a red "Person at the door"
  card should appear and the video border should start flashing.
- Step out of frame; the card should clear after roughly `ALERT_CLEAR_AFTER`
  seconds (default 2s).

If boxes are drawn on the video but no alert fires, detection confidence is
under `alert::kConfThresh` (default 0.50) — lower it in `src/alert_meta.h`,
re-run Steps 3–5.

If alerts flicker rapidly on/off, raise `ALERT_MIN_HITS` and/or
`ALERT_CLEAR_AFTER` (env vars, see table below) and restart `run_board.sh`.

---

## Step 8 — Make it survive reboots (optional)

`run_board.sh` already respawns the detector if it crashes, but a board
reboot will still need something to start it. A minimal systemd unit:

```ini
# /etc/systemd/system/smart-door.service
[Unit]
Description=Smart Door Monitor
After=network.target

[Service]
Type=simple
User=radxa
WorkingDirectory=/home/radxa/deploy
ExecStart=/home/radxa/deploy/run_board.sh
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now smart-door.service
sudo systemctl status smart-door.service   # check: active (running)
```

---

## Reference: environment variables

| Variable | Set in | Default | Effect |
|---|---|---|---|
| `NB` | `run_board.sh` | `yolov5s_rt_uint8_a733.nb` | model file passed to the binary |
| `PORT` | `stream_server.py` | `8090` | dashboard HTTP port |
| `YOLO_SOCK` | both | `/tmp/yolo_frames.sock` | must match on both sides |
| `ALERT_MIN_HITS` | `stream_server.py` | `2` | consecutive frames before `enter` fires |
| `ALERT_CLEAR_AFTER` | `stream_server.py` | `2.0` | seconds absent before `clear` fires |
| `ZOO_EXAMPLE` | `deploy.sh` | *(required)* | path to `<zoo>/examples/yolov5` |
| `BOARD` | `deploy.sh` | `radxa@192.168.1.35` | SSH target |

Override inline, e.g.:
```bash
ALERT_MIN_HITS=3 ALERT_CLEAR_AFTER=3.0 ./run_board.sh
```
