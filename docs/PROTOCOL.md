# Frame + Alert Wire Protocol

`SOCK_SEQPACKET` already preserves message boundaries, so **one socket
message = one frame** — no length-prefix parsing needed across reads. This
protocol adds a small fixed header in front of the JPEG bytes so a single
message carries both the image and what was detected in it.

## Layout (little-endian)

| Offset | Size | Field |
|---|---|---|
| 0 | 2 | magic `"YF"` |
| 2 | 1 | version = `1` |
| 3 | 1 | `n` = number of alert entries (0–3) |
| 4 | 4 | `jpeg_len` (u32) |
| 8 | 3×n | entries: `{alert_id u8, count u8, max_conf_pct u8}` |
| 8+3n | jpeg_len | JPEG bytes |

- **Alert IDs are ours, not COCO class indices:** `0=person, 1=dog, 2=cat`.
  This decouples the protocol from the model's label ordering.
- `count` is how many boxes of that class were seen in the frame (capped at
  255). `max_conf_pct` is the highest confidence among them, 0–100.
- Python validates `8 + 3n + jpeg_len == msg_len`. A short message is
  rejected outright — this also catches truncated/corrupt sends.

## Legacy compatibility

A raw JPEG with no header (starts `0xFF 0xD8`) is still accepted by the
server as a frame with zero alerts. This keeps old sanity-test scripts
(`s.send(open('dog.jpg','rb').read())`) working unmodified.

## Why not JSON?

A JSON header would work (~60 bytes against a 30–60 KB JPEG), but:
- The C++ side would need an allocation + serialization step in the hot NPU
  loop; the fixed struct here needs neither.
- Parsing a fixed 8-byte header + N×3-byte entries in Python is a couple of
  `struct.unpack_from` calls, not a JSON decode per frame.

## Debouncing is NOT in this protocol

The C++ side reports **what it saw in this single frame**, nothing more.
Turning per-frame flicker into stable `enter`/`update`/`clear` events (via a
minimum-consecutive-hits threshold and an absence timeout) is entirely a
server-side concern — see `Hub` in `server/stream_server.py`. This keeps the
NPU loop free of any state beyond "what did I just detect."
