#!/usr/bin/env python3
"""Smart Door dashboard: SEQPACKET ingest -> MJPEG + SSE alerts. Deps: flask only."""
import json
import os
import queue
import socket
import struct
import threading
import time
from collections import deque

from flask import Flask, Response, jsonify

# ---------------------------------------------------------------- config
SOCK_PATH      = os.environ.get("YOLO_SOCK") or os.environ.get("SOCK_PATH") or "/tmp/yolo_frames.sock"
HOST           = os.environ.get("HOST", "0.0.0.0")
PORT           = int(os.environ.get("PORT", "8090"))
CONFIRM_FRAMES = int(os.environ.get("CONFIRM_FRAMES", "3"))     # consecutive frames to raise
CLEAR_AFTER_S  = float(os.environ.get("CLEAR_AFTER_S", "2.0"))  # absence time to clear
FEED_TIMEOUT_S = float(os.environ.get("FEED_TIMEOUT_S", "3.0"))
HISTORY_MAX    = 200
RECV_MAX       = 4 * 1024 * 1024

# ---------------------------------------------------------------- protocol
MAGIC, VERSION = 0x414C4F59, 1
HDR = struct.Struct("<IBBHII")   # magic, ver, n_alerts, mask, jpeg_len, frame_id (16 B)
ENT = struct.Struct("<BB")       # alert_id, conf_pct
NAMES = {0: "person", 1: "dog", 2: "cat"}
assert HDR.size == 16


def parse_packet(buf):
    """-> (jpeg_bytes, {name: conf_pct}) or None if malformed."""
    # Legacy producer: bare JPEG (starts with FFD8), no metadata -> video only, no alerts.
    if len(buf) >= 2 and buf[0] == 0xFF and buf[1] == 0xD8:
        return bytes(buf), {}
    if len(buf) < HDR.size:
        return None
    magic, ver, n, _mask, jlen, _fid = HDR.unpack_from(buf, 0)
    if magic != MAGIC or ver != VERSION:
        return None
    end = HDR.size + n * ENT.size
    if end + jlen != len(buf):
        return None
    dets = {}
    for i in range(n):
        cid, conf = ENT.unpack_from(buf, HDR.size + i * ENT.size)
        name = NAMES.get(cid)
        if name and conf > dets.get(name, -1):
            dets[name] = conf
    return bytes(buf[end:end + jlen]), dets


# ---------------------------------------------------------------- shared state
class FrameHub:
    """Latest-frame mailbox. Writers publish, many MJPEG readers wait for new ids."""

    def __init__(self):
        self._cond = threading.Condition()
        self._jpeg, self._id = None, 0

    def publish(self, jpeg):
        with self._cond:
            self._jpeg, self._id = jpeg, self._id + 1
            self._cond.notify_all()

    def wait_next(self, last_id, timeout=5.0):
        with self._cond:
            self._cond.wait_for(lambda: self._id != last_id, timeout)
            return self._id, self._jpeg   # on timeout: stale frame (doubles as disconnect probe)


class _Client:
    __slots__ = ("q", "dead")

    def __init__(self):
        self.q = queue.Queue(maxsize=256)
        self.dead = False


class AlertEngine:
    """Debounced per-class alert state machine + SSE fan-out. All state under one lock."""

    def __init__(self):
        self._lock = threading.Lock()
        self._clients = set()
        self._history = deque(maxlen=HISTORY_MAX)
        self._active = {}                      # name -> {since,last_seen,conf}
        self._streak = {n: 0 for n in NAMES.values()}
        self._feed_ok = False
        self._last_frame = 0.0
        self._seq = 0

    # -- internals (caller holds lock)
    def _emit(self, event, payload):
        self._seq += 1
        payload["id"] = self._seq
        if event == "alert":
            self._history.append(payload)
        for c in list(self._clients):
            try:
                c.q.put_nowait((event, payload))
            except queue.Full:                 # slow consumer: drop it; it will resync on reconnect
                c.dead = True
                self._clients.discard(c)

    def _snapshot(self):
        return {
            "feed_ok": self._feed_ok,
            "active": [{"cls": n, "since": a["since"], "conf": a["conf"]} for n, a in self._active.items()],
            "history": list(self._history)[-50:],
        }

    # -- ingest side
    def observe(self, dets):
        now = time.time()
        with self._lock:
            self._last_frame = now
            if not self._feed_ok:
                self._feed_ok = True
                self._emit("feed", {"ok": True, "ts": now})
            for n in NAMES.values():
                if n in dets:
                    self._streak[n] += 1
                    a = self._active.get(n)
                    if a:
                        a["last_seen"], a["conf"] = now, dets[n]
                    elif self._streak[n] >= CONFIRM_FRAMES:
                        self._active[n] = {"since": now, "last_seen": now, "conf": dets[n]}
                        self._emit("alert", {"cls": n, "state": "enter", "conf": dets[n], "ts": now})
                else:
                    self._streak[n] = 0

    def tick(self):
        now = time.time()
        with self._lock:
            for n, a in list(self._active.items()):
                if now - a["last_seen"] >= CLEAR_AFTER_S:
                    del self._active[n]
                    self._emit("alert", {"cls": n, "state": "exit", "ts": now,
                                         "duration": round(now - a["since"], 1)})
            if self._feed_ok and now - self._last_frame > FEED_TIMEOUT_S:
                self._feed_ok = False
                self._streak = {n: 0 for n in NAMES.values()}
                self._emit("feed", {"ok": False, "ts": now})

    # -- SSE side
    def register(self):
        c = _Client()
        with self._lock:                       # atomic: snapshot + subscribe, no missed events
            self._clients.add(c)
            return c, self._snapshot()

    def unregister(self, c):
        with self._lock:
            self._clients.discard(c)

    def status(self):
        with self._lock:
            s = self._snapshot()
            s.pop("history")
            return s


hub, engine = FrameHub(), AlertEngine()


# ---------------------------------------------------------------- background threads
def _serve_conn(conn):
    conn.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
    conn.settimeout(2.0)
    buf = bytearray(RECV_MAX)
    view = memoryview(buf)
    while True:
        try:
            n = conn.recv_into(buf)
        except socket.timeout:
            continue
        except OSError:
            break
        if n == 0:
            break
        parsed = parse_packet(view[:n])
        if parsed is None:
            continue
        jpeg, dets = parsed
        hub.publish(jpeg)
        engine.observe(dets)


def ingest_loop():
    if os.path.exists(SOCK_PATH):
        os.unlink(SOCK_PATH)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    srv.bind(SOCK_PATH)
    os.chmod(SOCK_PATH, 0o666)
    srv.listen(1)
    print(f"[ingest] listening on {SOCK_PATH}", flush=True)
    while True:
        conn, _ = srv.accept()
        print("[ingest] detector connected", flush=True)
        try:
            _serve_conn(conn)
        finally:
            conn.close()
            print("[ingest] detector disconnected", flush=True)


def watchdog_loop():
    while True:
        time.sleep(0.5)
        engine.tick()


def start_background():
    for fn in (ingest_loop, watchdog_loop):
        threading.Thread(target=fn, daemon=True, name=fn.__name__).start()


# ---------------------------------------------------------------- HTTP
app = Flask(__name__)


def _mjpeg():
    last = 0
    while True:
        last, jpeg = hub.wait_next(last)
        if jpeg is None:
            continue
        yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
               + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")


def _sse(event, payload):
    return f"event: {event}\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n"


def _alerts():
    client, hello = engine.register()
    try:
        yield "retry: 2000\n\n"
        yield _sse("hello", hello)
        while not client.dead:
            try:
                ev, payload = client.q.get(timeout=10)
            except queue.Empty:
                yield ": ping\n\n"             # keepalive + detects dead sockets
                continue
            yield _sse(ev, payload)
    finally:
        engine.unregister(client)


@app.route("/")
def index():
    return Response(INDEX_HTML, mimetype="text/html")   # raw string: no Jinja brace clashes


@app.route("/stream.mjpeg")
def stream():
    r = Response(_mjpeg(), mimetype="multipart/x-mixed-replace; boundary=frame")
    r.headers["Cache-Control"] = "no-store"
    return r


@app.route("/alert-stream")
def alert_stream():
    r = Response(_alerts(), mimetype="text/event-stream")
    r.headers["Cache-Control"] = "no-cache"
    r.headers["X-Accel-Buffering"] = "no"
    return r


@app.route("/api/status")
def api_status():
    return jsonify(engine.status())


# ---------------------------------------------------------------- UI
INDEX_HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Smart Door</title>
<style>
:root{--bg:#0b0f14;--panel:#121923;--line:#1f2a37;--text:#e6edf3;--muted:#7d8b99;--red:#ff3b4e;--green:#2ecc71}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.4 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
header{display:flex;align-items:center;gap:12px;padding:12px 20px;border-bottom:1px solid var(--line)}
header h1{font-size:16px;margin:0;flex:1;letter-spacing:.3px}
.pill{padding:3px 10px;border-radius:999px;border:1px solid var(--line);color:var(--muted);font-size:12px}
.pill.ok{color:var(--green);border-color:#1d5c3a}.pill.bad{color:var(--red);border-color:#6b1d27}
main{display:grid;grid-template-columns:minmax(0,2fr) minmax(300px,1fr);gap:16px;padding:16px 20px;height:calc(100vh - 54px)}
@media(max-width:900px){main{grid-template-columns:1fr;height:auto}}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:12px;overflow:hidden;display:flex;flex-direction:column;min-height:0}
.video{position:relative;border:2px solid var(--line);border-radius:12px;background:#000;align-self:start;transition:border-color .4s}
.video img{display:block;width:100%;height:auto;border-radius:10px}
.video.alarm{border-color:var(--red);animation:flash 1s infinite}
@keyframes flash{50%{box-shadow:0 0 0 4px rgba(255,59,78,.35),0 0 28px rgba(255,59,78,.6)}}
.overlay{position:absolute;top:10px;left:10px;display:flex;gap:6px;flex-wrap:wrap}
.chip{background:rgba(255,59,78,.9);color:#fff;font-weight:600;padding:4px 10px;border-radius:8px;opacity:1;transition:opacity .7s}
.chip.fade{opacity:0}
.nofeed{position:absolute;inset:0;display:none;align-items:center;justify-content:center;background:rgba(0,0,0,.75);color:var(--muted);font-size:18px;border-radius:10px}
.nofeed.on{display:flex}
.ph{padding:12px 16px;border-bottom:1px solid var(--line);font-weight:600;display:flex;justify-content:space-between}
.ph span{color:var(--muted);font-weight:400}
#log{overflow-y:auto;padding:10px;display:flex;flex-direction:column;gap:8px;flex:1;min-height:200px}
.row{display:flex;gap:10px;align-items:center;padding:10px 12px;border-radius:10px;border:1px solid var(--line);background:#0f151d;transition:opacity 1.2s,background .6s,border-color .6s}
.row .t{color:var(--muted);font-variant-numeric:tabular-nums;font-size:12px}
.row .m{flex:1}.row .c{color:var(--muted);font-size:12px}
.row.enter.live{border-color:var(--red);background:rgba(255,59,78,.12);animation:pulse 1s infinite}
@keyframes pulse{50%{background:rgba(255,59,78,.28)}}
.row.enter.ended{opacity:.45}
.row.exit{border-color:#1d5c3a;color:var(--green)}
.row.fresh{animation:slide .25s ease-out}
@keyframes slide{from{transform:translateY(-8px);opacity:0}}
.empty{color:var(--muted);text-align:center;padding:24px}
</style></head>
<body>
<header>
  <h1>🚪 Smart Door · Live Monitor</h1>
  <span id="feed" class="pill">feed: —</span>
  <span id="conn" class="pill">alerts: connecting…</span>
</header>
<main>
  <div class="video" id="video">
    <img id="cam" src="/stream.mjpeg" alt="live camera">
    <div class="overlay" id="chips"></div>
    <div class="nofeed" id="nofeed">NO CAMERA FEED</div>
  </div>
  <section class="panel">
    <div class="ph">Live System Alerts <span id="count"></span></div>
    <div id="log"><div class="empty" id="empty">No events yet.</div></div>
  </section>
</main>
<script>
(()=>{
const $=id=>document.getElementById(id);
const ICON={person:"🧍",dog:"🐕",cat:"🐈"};
const LABEL={person:"Person at the door",dog:"Dog detected",cat:"Cat detected"};
const MAX_ROWS=200;
const openRow={};   // cls -> live log row
const chips={};     // cls -> chip element
const baseTitle=document.title;
const cap=s=>s[0].toUpperCase()+s.slice(1);
const hhmmss=ts=>new Date(ts*1000).toLocaleTimeString([], {hour12:false});

function syncAlarm(){
  const n=Object.keys(chips).filter(k=>!chips[k].classList.contains("fade")).length;
  $("video").classList.toggle("alarm",n>0);
  document.title=n>0?"🔴 ALERT · "+baseTitle:baseTitle;
}
function showChip(cls){
  if(chips[cls]){chips[cls].classList.remove("fade");syncAlarm();return;}
  const c=document.createElement("div");c.className="chip";
  c.textContent=ICON[cls]+" "+cls.toUpperCase();
  $("chips").appendChild(c);chips[cls]=c;syncAlarm();
}
function hideChip(cls){
  const c=chips[cls];if(!c)return;
  c.classList.add("fade");syncAlarm();
  setTimeout(()=>{if(chips[cls]===c&&c.classList.contains("fade")){c.remove();delete chips[cls];}},750);
}
function row(cls,text,conf,ts,kind,fresh){
  const e=$("empty");if(e)e.remove();
  const r=document.createElement("div");r.className="row "+kind+(fresh?" fresh":"");
  const t=document.createElement("span");t.className="t";t.textContent=hhmmss(ts);
  const m=document.createElement("span");m.className="m";m.textContent=(ICON[cls]||"")+" "+text;
  r.append(t,m);
  if(conf!=null){const c=document.createElement("span");c.className="c";c.textContent=conf+"%";r.append(c);}
  const log=$("log");log.prepend(r);
  while(log.children.length>MAX_ROWS)log.lastChild.remove();
  $("count").textContent=log.children.length+" events";
  return r;
}
function apply(ev,fresh){
  if(ev.state==="enter"){
    openRow[ev.cls]=row(ev.cls,LABEL[ev.cls],ev.conf,ev.ts,"enter live",fresh);
    showChip(ev.cls);
  }else{
    const o=openRow[ev.cls];
    if(o){o.classList.remove("live");o.classList.add("ended");delete openRow[ev.cls];}
    row(ev.cls,cap(ev.cls)+" left · "+ev.duration+"s",null,ev.ts,"exit",fresh);
    hideChip(ev.cls);
  }
}
function setFeed(ok){
  $("feed").textContent="feed: "+(ok?"live":"lost");
  $("feed").className="pill "+(ok?"ok":"bad");
  $("nofeed").classList.toggle("on",!ok);
}

const es=new EventSource("/alert-stream");
es.onopen=()=>{$("conn").textContent="alerts: live";$("conn").className="pill ok";};
es.onerror=()=>{$("conn").textContent="alerts: reconnecting…";$("conn").className="pill bad";};
es.addEventListener("hello",e=>{                       // full resync on every (re)connect
  const s=JSON.parse(e.data);
  $("log").replaceChildren();
  Object.keys(openRow).forEach(k=>delete openRow[k]);
  Object.keys(chips).forEach(k=>{chips[k].remove();delete chips[k];});
  const empty=document.createElement("div");empty.className="empty";empty.id="empty";empty.textContent="No events yet.";
  $("log").append(empty);
  s.history.forEach(ev=>apply(ev,false));
  s.active.forEach(a=>{if(!openRow[a.cls])apply({cls:a.cls,state:"enter",conf:a.conf,ts:a.since},false);showChip(a.cls);});
  setFeed(s.feed_ok);
});
es.addEventListener("alert",e=>apply(JSON.parse(e.data),true));
es.addEventListener("feed",e=>setFeed(JSON.parse(e.data).ok));

$("cam").onerror=()=>setTimeout(()=>{$("cam").src="/stream.mjpeg?"+Date.now();},2000);
})();
</script></body></html>
"""

if __name__ == "__main__":
    start_background()
    # use_reloader=False is mandatory: the reloader would spawn a 2nd process and a 2nd ingest thread.
    app.run(host=HOST, port=PORT, threaded=True, use_reloader=False)
