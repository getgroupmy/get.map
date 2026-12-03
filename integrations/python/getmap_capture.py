"""Drop-in capture for the route servers: copy this one file into the repo.

    get.route          (bottle)   in pool_server.py, after `app = bottle.Bottle()`:
                                      import getmap_capture
                                      getmap_capture.install_bottle(source="get_route", app=app)
    get.route.backup   (bottle)   in run.py, after `import routes`:
                                      import getmap_capture
                                      getmap_capture.install_bottle(source="get_route_backup")
    get.route.apple    (FastAPI)  in app/main.py, after `app = FastAPI(...)`:
                                      from . import getmap_capture
                                      getmap_capture.install_fastapi(app, source="get_route_apple")

Settings (environment):

    GETMAP_URL        get.map, e.g. http://192.168.1.50:8600. Without it nothing is sent.
    GETMAP_KEY        get.map's CAPTURE_API_KEY
    GETMAP_SPOOL_DIR  a folder (on the NAS: a mounted volume) where captures wait while
                      get.map can't be reached; they are sent, oldest first, once it is
                      back. Without it, captures made while get.map is down are dropped.
    GETMAP_SPOOL_MB   the most the folder may hold (default 1024); past that the
                      newest captures are dropped, never the answers themselves.

Sending never slows or breaks an answer: events go into a small in-memory queue
and one background thread posts them in batches. Every event carries its own id,
so a batch that is sent twice is stored once. Uses only the standard library.
"""
import json
import os
import queue
import threading
import time
import urllib.request
import uuid

ENDPOINTS = {
    "routes/search": "routes_search", "places/search": "places_search", "places/details": "places_details",
    "geocode/reverse": "geocode_reverse", "jams/search": "jams_search", "alerts/search": "alerts_search",
    "directions": "routes_search",
}
stats = {"queued": 0, "sent": 0, "dropped": 0, "failed_batches": 0, "spooled": 0, "replayed": 0,
         "last_error": None, "last_sent_at": None}
_q = queue.Queue(maxsize=int(os.environ.get("GETMAP_QUEUE", "5000")))
_started = False
_lock = threading.Lock()
RETRY_SECONDS = 30


def _url():
    return (os.environ.get("GETMAP_URL") or "").rstrip("/")


def _spool_dir():
    return os.environ.get("GETMAP_SPOOL_DIR") or ""


def endpoint_for(path):
    clean = path.strip("/")
    if clean.startswith("waze/"):
        clean = clean[len("waze/"):]
    return ENDPOINTS.get(clean)


def submit(event):
    """Queue one capture event (see get.map's server.py for the fields)."""
    if not _url():
        return
    _ensure_thread()
    event.setdefault("id", str(uuid.uuid4()))
    event.setdefault("captured_at", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    try:
        _q.put_nowait(event)
        stats["queued"] += 1
    except queue.Full:
        stats["dropped"] += 1


def _ensure_thread():
    global _started
    with _lock:
        if not _started:
            threading.Thread(target=_sender, name="getmap-capture", daemon=True).start()
            _started = True


def _post(events):
    data = json.dumps({"events": events}, ensure_ascii=False, default=str).encode()
    req = urllib.request.Request(_url() + "/capture", data=data, method="POST", headers={
        "Content-Type": "application/json", "X-Capture-Key": os.environ.get("GETMAP_KEY", "")})
    with urllib.request.urlopen(req, timeout=10) as r:
        r.read()


# ---- the spool: captures wait here (on the NAS) while get.map is down -----------------

def _spool_files():
    d = _spool_dir()
    if not d or not os.path.isdir(d):
        return []
    return sorted(os.path.join(d, n) for n in os.listdir(d) if n.endswith(".jsonl"))


def _spool_bytes():
    total = 0
    for p in _spool_files():
        try:
            total += os.path.getsize(p)
        except OSError:
            pass
    return total


def spool(events):
    """Keep a batch on disk for later. Returns False when there is no spool or it is full."""
    d = _spool_dir()
    if not d:
        return False
    try:
        os.makedirs(d, exist_ok=True)
        if _spool_bytes() > float(os.environ.get("GETMAP_SPOOL_MB", "1024")) * 1024 * 1024:
            return False
        # One file per hour; appends of whole lines from this one thread.
        path = os.path.join(d, time.strftime("capture-%Y%m%d-%H.jsonl", time.gmtime()))
        with open(path, "a", encoding="utf-8") as f:
            for ev in events:
                f.write(json.dumps(ev, ensure_ascii=False, default=str) + "\n")
        stats["spooled"] += len(events)
        return True
    except OSError as e:
        stats["last_error"] = f"spool: {e}"
        return False


def replay_spool(max_batches=50):
    """Send what the spool holds, oldest file first. Stops at the first failure."""
    current = time.strftime("capture-%Y%m%d-%H.jsonl", time.gmtime())
    for path in _spool_files():
        if max_batches <= 0:
            return
        # The file being written to this hour is sent once the hour is over, unless
        # it is the only thing left to do.
        if os.path.basename(path) == current and _q.qsize():
            return
        try:
            with open(path, encoding="utf-8") as f:
                events = [json.loads(line) for line in f if line.strip()]
        except (OSError, ValueError) as e:
            stats["last_error"] = f"spool file {os.path.basename(path)}: {e}"
            try:
                os.replace(path, path + ".bad")
            except OSError:
                pass
            continue
        for i in range(0, len(events), 200):
            _post(events[i:i + 200])   # raises when get.map is down: the file stays
            max_batches -= 1
        os.remove(path)
        stats["replayed"] += len(events)


def _sender():
    next_replay = 0.0
    while True:
        try:
            batch = [_q.get(timeout=RETRY_SECONDS)]
        except queue.Empty:
            batch = []
        deadline = time.monotonic() + 1.0
        while batch and len(batch) < 200 and time.monotonic() < deadline:
            try:
                batch.append(_q.get(timeout=max(0.01, deadline - time.monotonic())))
            except queue.Empty:
                break
        if batch:
            try:
                _post(batch)
                stats["sent"] += len(batch)
                stats["last_sent_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            except Exception as e:  # noqa: BLE001  get.map down, slow or refusing
                stats["failed_batches"] += 1
                stats["last_error"] = str(e)[:200]
                if not spool(batch):
                    stats["dropped"] += len(batch)
                next_replay = time.monotonic() + RETRY_SECONDS
                continue
        if time.monotonic() >= next_replay and _spool_files():
            try:
                replay_spool()
            except Exception as e:  # noqa: BLE001
                stats["last_error"] = f"replay: {str(e)[:200]}"
                next_replay = time.monotonic() + RETRY_SECONDS


def _event(source, path, query, status, body_text, started, client_ref=None):
    endpoint = endpoint_for(path)
    if endpoint is None or status == 401:
        return None
    try:
        body = json.loads(body_text) if body_text else None
    except ValueError:
        body = None
    if endpoint == "routes_search" and path.strip("/") == "directions":
        query = {**query, "from": query.get("origin"), "to": query.get("destination")}
    return {
        "source": source, "endpoint": endpoint, "request": query, "response": body,
        "status_code": status, "latency_ms": int((time.monotonic() - started) * 1000),
        "error": body.get("error") if isinstance(body, dict) and status >= 400 else None,
        "client_ref": client_ref,   # GET.ride's hashed user id, from the X-Client-Ref header
    }


def status():
    """What /health can show: whether capture is on and how it is going."""
    return {"enabled": bool(_url()), "spool_files": len(_spool_files()), **stats}


# ---- bottle (get.route, get.route.backup) ----------------------------------------------

def install_bottle(source, app=None):
    import bottle
    app = app or bottle.default_app()

    @app.hook("before_request")
    def _start():
        bottle.request.environ["getmap.started"] = time.monotonic()

    def plugin(callback):
        def wrapper(*args, **kwargs):
            body = callback(*args, **kwargs)
            try:
                if isinstance(body, (str, bytes)) and endpoint_for(bottle.request.path):
                    q = {k: bottle.request.query.getunicode(k) for k in bottle.request.query.keys()}
                    started = bottle.request.environ.get("getmap.started", time.monotonic())
                    ev = _event(source, bottle.request.path, q, bottle.response.status_code,
                                body.decode() if isinstance(body, bytes) else body, started,
                                bottle.request.get_header("X-Client-Ref"))
                    if ev:
                        submit(ev)
            except Exception:  # noqa: BLE001
                pass   # capture must never break an answer
            return body
        return wrapper

    app.install(plugin)


# ---- FastAPI / Starlette (get.route.apple) ---------------------------------------------

def install_fastapi(app, source):
    from starlette.responses import Response

    @app.middleware("http")
    async def _capture(request, call_next):
        started = time.monotonic()
        response = await call_next(request)
        if not endpoint_for(request.url.path):
            return response
        chunks = [c async for c in response.body_iterator]
        body = b"".join(chunks)
        try:
            ev = _event(source, request.url.path, dict(request.query_params), response.status_code,
                        body.decode("utf-8", "replace"), started, request.headers.get("X-Client-Ref"))
            if ev:
                submit(ev)
        except Exception:  # noqa: BLE001
            pass
        return Response(body, status_code=response.status_code, headers=dict(response.headers),
                        media_type=response.media_type)
