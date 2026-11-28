#!/usr/bin/env bash
# scripts/deploy.sh — run on the x86_64 build machine.
# Requires: cross toolchain sourced per the Radxa docs, ZOO_EXAMPLE pointing
# at <awnpu_model_zoo>/examples/yolov5.
set -euo pipefail
: "${ZOO_EXAMPLE:?set ZOO_EXAMPLE=<zoo>/examples/yolov5}"
BOARD="${BOARD:-radxa@192.168.1.35}"
HERE="$(cd "$(dirname "$0")/.." && pwd)"

echo "[1/4] patching vendor example (idempotent)…"
"$HERE/patches/apply_patch.sh" "$ZOO_EXAMPLE"

echo "[2/4] building…"
make -C "$ZOO_EXAMPLE/build" -j"$(nproc)"

echo "[3/4] locating binary…"
BIN="$(find "$ZOO_EXAMPLE" -name yolov5_demo_a733 -type f | head -n1)"
[ -n "$BIN" ] || { echo "yolov5_demo_a733 not found under $ZOO_EXAMPLE"; exit 1; }
echo "    found: $BIN"

echo "[4/4] shipping to $BOARD…"
ssh "$BOARD" 'mkdir -p ~/deploy'
scp "$BIN" "$HERE/server/stream_server.py" "$HERE/scripts/run_board.sh" "$BOARD:~/deploy/"
ssh "$BOARD" 'chmod +x ~/deploy/run_board.sh ~/deploy/yolov5_demo_a733'

echo
echo "Deployed. On the board:"
echo "  cd ~/deploy && ./run_board.sh"
echo
echo "(First time only: also copy the .nb model + NPU shared libs into ~/deploy,"
echo " and 'sudo apt install -y python3-flask' on the board.)"
