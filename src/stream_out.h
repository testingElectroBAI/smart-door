#pragma once
// Non-blocking frame sink: one SOCK_SEQPACKET message per frame = [16B header][alert entries][JPEG].
// Never stalls the NPU loop: slow/absent consumer => frame dropped. Reconnects lazily.
#include <sys/types.h>
#include <sys/socket.h>
#include <sys/uio.h>
#include <sys/un.h>
#include <unistd.h>
#include <cerrno>
#include <cstddef>
#include <cstdint>
#include <cstring>

namespace alertproto {
constexpr uint32_t kMagic = 0x414C4F59u;   // "YOLA" on the wire (little-endian)
constexpr uint8_t  kVersion = 1;
enum AlertId : uint8_t { PERSON = 0, DOG = 1, CAT = 2, COUNT = 3 };

#pragma pack(push, 1)
struct Header { uint32_t magic; uint8_t version, n_alerts; uint16_t mask; uint32_t jpeg_len, frame_id; };
struct Entry  { uint8_t id, conf_pct; };
#pragma pack(pop)
static_assert(sizeof(Header) == 16, "header must be 16 bytes");

// COCO-80: person=0, cat=15, dog=16. Returns -1 for classes we don't alert on.
inline int coco_to_alert(int c) { return c == 0 ? PERSON : c == 16 ? DOG : c == 15 ? CAT : -1; }

struct AlertSet {                          // one entry per class, max confidence wins
    Entry e[COUNT]; uint8_t n = 0; uint16_t mask = 0;
    void add(int id, float score) {
        uint8_t pct = score <= 0.f ? 0 : score >= 1.f ? 100 : (uint8_t)(score * 100.f + 0.5f);
        for (uint8_t i = 0; i < n; ++i)
            if (e[i].id == id) { if (pct > e[i].conf_pct) e[i].conf_pct = pct; return; }
        e[n++] = {(uint8_t)id, pct}; mask |= (uint16_t)(1u << id);
    }
    // Convenience: feed a raw COCO class id + score; ignores unwatched classes / low scores.
    void add_coco(int coco_id, float score, float min_conf = 0.45f) {
        int id = coco_to_alert(coco_id);
        if (id >= 0 && score >= min_conf) add(id, score);
    }
};
}  // namespace alertproto

class FrameSink {
    int fd_ = -1, tick_ = 0;
    uint32_t frame_id_ = 0;
    const char* path_;
    bool connect_() {
        fd_ = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
        if (fd_ < 0) return false;
        sockaddr_un a{}; a.sun_family = AF_UNIX;
        strncpy(a.sun_path, path_, sizeof(a.sun_path) - 1);
        if (connect(fd_, (sockaddr*)&a, sizeof a) < 0) { close(fd_); fd_ = -1; return false; }
        int sz = 1 << 20; setsockopt(fd_, SOL_SOCKET, SO_SNDBUF, &sz, sizeof sz);
        return true;
    }
public:
    explicit FrameSink(const char* p = "/tmp/yolo_frames.sock") : path_(p) {}
    ~FrameSink() { if (fd_ >= 0) close(fd_); }

    // Never blocks. true = delivered, false = dropped / not connected.
    bool push(const uint8_t* jpg, size_t n, const alertproto::AlertSet& al) {
        if (fd_ < 0 && ((tick_++ % 25) || !connect_())) return false;  // retry ~every 25 frames
        alertproto::Header h{alertproto::kMagic, alertproto::kVersion, al.n, al.mask,
                             (uint32_t)n, frame_id_++};
        iovec iov[3] = {{&h, sizeof h},
                        {const_cast<alertproto::Entry*>(al.e), al.n * sizeof(alertproto::Entry)},
                        {const_cast<uint8_t*>(jpg), n}};
        msghdr m{}; m.msg_iov = iov; m.msg_iovlen = 3;
        const size_t total = sizeof h + al.n * sizeof(alertproto::Entry) + n;
        ssize_t r = sendmsg(fd_, &m, MSG_DONTWAIT | MSG_NOSIGNAL);
        if (r == (ssize_t)total) return true;
        if (r < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EMSGSIZE)) return false;  // drop
        close(fd_); fd_ = -1; return false;                                                           // reconnect later
    }
    // Backward compatible: existing call sites keep working (no alerts).
    bool push(const uint8_t* jpg, size_t n) { return push(jpg, n, alertproto::AlertSet{}); }
};
