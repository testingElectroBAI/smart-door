#!/usr/bin/env bash
# Idempotent: patches awnpu_model_zoo examples/yolov5 to push frames+alerts to FrameSink.
# usage: patches/apply_patch.sh /path/to/awnpu_model_zoo-*/examples/yolov5
set -euo pipefail
Z=${1:?usage: $0 <zoo>/examples/yolov5}
HERE=$(cd "$(dirname "$0")/.." && pwd)
P="$Z/yolov5_post.cpp"
[ -f "$P" ] || { echo "no $P" >&2; exit 1; }

# 1. Copy the extended stream_out.h (adds alertproto namespace + AlertSet)
cp "$HERE/src/stream_out.h" "$Z/stream_out.h"
echo "[patch] copied stream_out.h"

# 2. Add #include if not already present (idempotent)
if ! grep -q 'stream_out.h' "$P"; then
  sed -i '/#include "model_config.h"/a #include "stream_out.h"' "$P"
  echo "[patch] added #include stream_out.h"
fi

# 3. Replace bare imwrite with legacy push() - only if not yet patched (idempotent)
if grep -q 'cv::imwrite("output_yolov5.png", image);' "$P"; then
  sed -i 's|^\(\s*\)cv::imwrite("output_yolov5.png", image);|\1{ static FrameSink g_sink; std::vector<uint8_t> jpg; cv::imencode(".jpg", image, jpg, {cv::IMWRITE_JPEG_QUALITY, 80}); g_sink.push(jpg.data(), jpg.size()); }|' "$P"
  echo "[patch] replaced imwrite with push()"
fi

# 4. Upgrade bare push() to alert-aware push() - only if not yet upgraded (idempotent)
if grep -q 'g_sink\.push(jpg\.data(), jpg\.size());' "$P"; then
  sed -i 's|{ static FrameSink g_sink; std::vector<uint8_t> jpg; cv::imencode(".jpg", image, jpg, {cv::IMWRITE_JPEG_QUALITY, 80}); g_sink.push(jpg.data(), jpg.size()); }|{ static FrameSink g_sink; alertproto::AlertSet _al; for (const auto\& _o : objects) _al.add_coco(_o.label, _o.prob); std::vector<uint8_t> jpg; cv::imencode(".jpg", image, jpg, {cv::IMWRITE_JPEG_QUALITY, 80}); g_sink.push(jpg.data(), jpg.size(), _al); }|' "$P"
  echo "[patch] upgraded push() to alert-aware push()"
fi

# 5. Sanity check: all three key identifiers must now be in the post.cpp
grep -q 'FrameSink'   "$P" || { echo "FAIL: FrameSink not found in $P"   >&2; exit 1; }
grep -q 'stream_out'  "$P" || { echo "FAIL: stream_out not found in $P"  >&2; exit 1; }
grep -q 'add_coco'    "$P" || { echo "FAIL: add_coco not found in $P"    >&2; exit 1; }
echo "[patch] sanity check passed"

# 6. Optional: webcam loop patch for main.cpp
if [ -f "$HERE/patches/main_webcam.patch" ] && ! grep -q 'VideoCapture' "$Z/main.cpp"; then
  patch -N "$Z/main.cpp" < "$HERE/patches/main_webcam.patch"
  echo "[patch] applied main_webcam.patch"
fi

echo "[patch] done: $Z"
