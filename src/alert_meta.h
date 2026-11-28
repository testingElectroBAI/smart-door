#pragma once
// alert_meta.h — target-class detection accumulator for the Smart Door alert
// pipeline. Included by stream_out.h. Header-only, no allocation, no deps
// beyond <cstdint>/<cstring>.

#include <cstdint>
#include <cstring>

namespace alert {

enum Id : uint8_t { PERSON = 0, DOG = 1, CAT = 2, N_ALERTS = 3 };

// Must be >= the detector's own box/confidence threshold, otherwise this
// has no effect (every box that gets drawn would also alert).
constexpr float kConfThresh = 0.50f;

inline int id_from_label(const char* name) {
    if (!std::strcmp(name, "person")) return PERSON;
    if (!std::strcmp(name, "dog"))    return DOG;
    if (!std::strcmp(name, "cat"))    return CAT;
    return -1;
}

// Per-frame accumulator. Construct fresh for every frame.
struct Meta {
    uint8_t count[N_ALERTS] = {0, 0, 0};   // detections of this class in the frame
    uint8_t conf [N_ALERTS] = {0, 0, 0};   // max confidence seen, as a percent (0-100)

    void add(const char* label, float score) {
        if (score < kConfThresh) return;
        int id = id_from_label(label);
        if (id < 0) return;
        if (count[id] < 255) ++count[id];
        int pct = (int)(score * 100.f + 0.5f);
        if (pct > 100) pct = 100;
        if (pct > conf[id]) conf[id] = (uint8_t)pct;
    }
};

}  // namespace alert
