// patches/HOOK_SNIPPET.cpp — reference only, not compiled.
//
// This is what apply_patch.sh tries to do automatically. If your vendor
// yolov5_post.cpp doesn't match the imwrite() marker it looks for, apply
// these three edits by hand. Replace the /* … */ placeholders with whatever
// your copy of the vendor code actually calls its label string, its score,
// and its detection loop variable — the shape of the loop varies by zoo
// release but the box/label/score values are always there somewhere near
// the drawing code.

#include "alert_meta.h"                       // (1) NEW — next to stream_out.h's include

// ... inside the function that does NMS + draws boxes, before the loop:
alert::Meta meta;                             // (2) NEW — fresh per frame

for (/* each final detection after NMS */) {
    const char* name  = /* labels[det.cls] */;        // same string you already draw
    float       score = /* det.score */;              // same value you already draw
    /* existing cv::rectangle(...) + cv::putText(...) calls, unchanged */
    meta.add(name, score);                    // (2) NEW — one line inside the existing loop
}

/* existing: cv::imencode(".jpg", img, jpeg, {cv::IMWRITE_JPEG_QUALITY, 80}); */
g_sink.push(jpeg, meta);                      // (3) CHANGED — was g_sink.push(jpeg)
