#!/usr/bin/env bash
# scripts/run_board.sh — run on the Cubie A7Z, from ~/deploy.
set -u
cd "$(dirname "$0")"

NB="${NB:-yolov5s_rt_uint8_a733.nb}"
export LD_LIBRARY_PATH="$PWD:${LD_LIBRARY_PATH:-}"
export PORT="${PORT:-8090}"
export YOLO_SOCK="${YOLO_SOCK:-/tmp/yolo_frames.sock}"
export ALERT_MIN_HITS="${ALERT_MIN_HITS:-2}"
export ALERT_CLEAR_AFTER="${ALERT_CLEAR_AFTER:-2.0}"

python3 stream_server.py &
SRV=$!
trap 'kill "$SRV" 2>/dev/null' EXIT
trap 'exit 130' INT TERM

# Wait for the server to create the socket before the detector tries to connect.
for _ in $(seq 50); do
  [ -S "$YOLO_SOCK" ] && break
  sleep 0.1
done

while true; do
  ./yolov5_demo_a733 -nb "$NB" -i webcam
  echo "detector exited ($?), restarting in 1s"
  sleep 1
done
