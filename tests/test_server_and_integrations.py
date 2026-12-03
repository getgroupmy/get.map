import asyncio
import json

import httpx
from fastapi.testclient import TestClient

from getmap import config
from getmap.backfill import event_from_row
from getmap.normalize import normalize
from getmap.pipeline import Pipeline
from getmap.server import create_app
from getmap.store import SpoolStore


class Recorder:
    """A store that keeps bundles in memory."""

    def __init__(self):
        self.bundles = []

    async def write(self, b):
        self.bundles.append(b)

    async def close(self):
        pass


def make_app(monkeypatch, upstream_handler=None):
    monkeypatch.setattr(config, "CAPTURE_API_KEY", "k")
    monkeypatch.setitem(config.UPSTREAMS, "get_route", "http://pool:8000")
    store = Recorder()
    client = httpx.AsyncClient(transport=httpx.MockTransport(upstream_handler or (lambda r: httpx.Response(404))))
    pipe = Pipeline(store, client, enrich_osm=False, enrich_weather=False)
    return create_app(store=store, client=client, pipeline=pipe), store


def test_capture_needs_key_and_valid_source(monkeypatch):
    app, store = make_app(monkeypatch)
    with TestClient(app) as c:
        assert c.post("/capture", json={"source": "get_route"}).status_code == 401
        h = {"X-Capture-Key": "k"}
        assert c.post("/capture", json={"source": "nope", "endpoint": "other"}, headers=h).status_code == 400
        r = c.post("/capture", headers=h, json={"events": [
            {"source": "get_ride", "endpoint": "places_search", "request": {"q": "klcc"},
             "response": {"places": [{"name": "KLCC", "lat": 3.1579, "lng": 101.7116}]}}]})
        assert r.status_code == 202 and r.json()["accepted"] == 1
        assert c.get("/health").json() == {"status": "ok"}
        assert c.get("/health", headers=h).json()["accepted"] == 1
    assert store.bundles[0]["places"][0][0]["name"] == "KLCC"


def test_tap_passes_the_answer_through_and_records_it(monkeypatch, waze_routes):
    seen = {}

    def upstream(request):
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("X-Route-Key")
        return httpx.Response(200, json=waze_routes)
    app, store = make_app(monkeypatch, upstream)
    with TestClient(app) as c:
        r = c.get("/tap/get_route/routes/search?from=51.5,-0.12&to=51.47,-0.45&max_routes=1",
                  headers={"X-Route-Key": "route-secret"})
        assert r.status_code == 200 and r.json() == waze_routes
    assert seen["url"].startswith("http://pool:8000/routes/search?from=51.5")
    assert seen["key"] == "route-secret"
    assert len(store.bundles) == 1 and len(store.bundles[0]["routes"]) == 3


def test_fastapi_drop_in(monkeypatch, waze_routes):
    import getmap_capture
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse

    sent = []
    monkeypatch.setattr(getmap_capture, "submit", sent.append)
    app = FastAPI()

    @app.get("/routes/search")
    async def rs():
        return JSONResponse(waze_routes)

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    getmap_capture.install_fastapi(app, source="get_route_apple")
    with TestClient(app) as c:
        assert c.get("/routes/search?from=1,2&to=3,4").json() == waze_routes
        c.get("/health")
    assert len(sent) == 1 and sent[0]["source"] == "get_route_apple" and sent[0]["request"]["from"] == "1,2"
    assert len(normalize(sent[0])["routes"]) == 3


def test_bottle_drop_in(monkeypatch):
    import bottle
    from webtest_lite import call
    import getmap_capture

    sent = []
    monkeypatch.setattr(getmap_capture, "submit", sent.append)
    app = bottle.Bottle()

    @app.get("/waze/places/search")
    def ps():
        bottle.response.content_type = "application/json"
        return json.dumps({"places": [{"name": "KLCC", "location": {"lat": 3.1579, "lng": 101.7116}}]})

    getmap_capture.install_bottle(source="get_route", app=app)
    status, body = call(app, "/waze/places/search?query=klcc")
    assert status.startswith("200") and json.loads(body)["places"][0]["name"] == "KLCC"
    assert sent[0]["endpoint"] == "places_search" and sent[0]["request"] == {"query": "klcc"}


def test_backfill_row_with_cut_raw_response():
    import datetime
    cut = '{"from": {"lat": 3.1, "lng": 101.7}, "routes": [{"name": "E7", "polyline": [{"lat": 3.1, '
    row = ("2b0b6f3e-0000-4000-8000-000000000001", datetime.datetime(2026, 11, 1, tzinfo=datetime.timezone.utc),
           "waze", 3.1, 101.7, 3.0, 101.6, True, 200, 48.2, 49.0, "E7", None, 900, cut)
    ev = event_from_row(row)
    out = normalize(ev)
    assert ev["source"] == "get_route" and out["routes"][0]["distance_meters"] == 48200
    assert out["routes"][0]["duration_seconds"] == 2940


def test_drop_in_spools_while_getmap_is_down_and_replays_once_back(monkeypatch, tmp_path):
    """The route servers keep captures on the NAS while the Mac mini is away, then send them."""
    import getmap_capture

    monkeypatch.setenv("GETMAP_URL", "http://getmap:8600")
    monkeypatch.setenv("GETMAP_SPOOL_DIR", str(tmp_path))
    received, up = [], {"ok": False}

    def fake_post(events):
        if not up["ok"]:
            raise OSError("connection refused")
        received.extend(events)

    monkeypatch.setattr(getmap_capture, "_post", fake_post)
    events = [{"id": f"e{i}", "source": "get_route", "endpoint": "routes_search"} for i in range(450)]

    # get.map is down: the batch goes to the spool instead of being dropped.
    try:
        getmap_capture._post(events)
    except OSError:
        assert getmap_capture.spool(events)
    files = getmap_capture._spool_files()
    assert len(files) == 1 and sum(1 for _ in open(files[0])) == 450

    # Still down: replay leaves the file where it is.
    try:
        getmap_capture.replay_spool()
    except OSError:
        pass
    assert getmap_capture._spool_files() == files

    # Back: everything is sent once, in batches of at most 200, and the file is gone.
    up["ok"] = True
    getmap_capture.replay_spool()
    assert [e["id"] for e in received] == [f"e{i}" for i in range(450)]
    assert getmap_capture._spool_files() == []


def test_drop_in_spool_has_a_size_limit(monkeypatch, tmp_path):
    import getmap_capture

    monkeypatch.setenv("GETMAP_SPOOL_DIR", str(tmp_path))
    monkeypatch.setenv("GETMAP_SPOOL_MB", "0.001")        # ~1 KB
    big = [{"id": str(i), "response": "x" * 500} for i in range(5)]
    assert getmap_capture.spool(big)                      # under the limit: kept
    assert not getmap_capture.spool(big)                  # over it: refused (counted as dropped)
    monkeypatch.delenv("GETMAP_SPOOL_DIR")
    assert not getmap_capture.spool(big)                  # no spool configured


def test_drop_in_gives_every_event_an_id(monkeypatch):
    import getmap_capture

    monkeypatch.setenv("GETMAP_URL", "http://getmap:8600")
    monkeypatch.setattr(getmap_capture, "_ensure_thread", lambda: None)
    ev = {"source": "get_route", "endpoint": "routes_search"}
    getmap_capture.submit(ev)
    assert ev["id"] and ev["captured_at"].endswith("Z")
    assert getmap_capture._q.get_nowait() is ev
