"""Sentry (2026-12-21): off without a DSN, and no personal data in what it would send."""

import os
import sys

import sentry_sdk
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sentry_sdk.transport import Transport

from app import observability

# A bare word like "private" also matches checkout paths (macOS /private/tmp) that Sentry
# legitimately sends in frame abs_path and sys.argv; a token can't occur in any path.
MARKER = "pd-7f3c9a1e5b"


def _server_layout():
    # Where this checkout and interpreter actually live, so the check holds under any root.
    return os.path.dirname(os.path.dirname(os.path.abspath(observability.__file__))), sys.prefix


class _Capture(Transport):
    def __init__(self, options=None):
        super().__init__(options)
        self.events = []

    def capture_envelope(self, envelope):
        for item in envelope.items:
            if item.type == "event":
                self.events.append(item.payload.json)


def test_off_without_a_dsn():
    assert observability.init_sentry(None, "test", 0.0) is False
    assert observability.init_sentry("", "test", 0.0) is False


def test_scrub_keeps_method_and_path_only():
    event = {
        "request": {"method": "GET", "url": "https://api.example/x?search=me", "headers": {"Cookie": "a"},
                    "cookies": {"a": "b"}, "data": {"q": 1}, "query_string": "search=me", "env": {"REMOTE_ADDR": "1.2.3.4"}},
        "user": {"ip_address": "1.2.3.4"},
        "exception": {"values": [{"stacktrace": {"frames": [{"function": "f", "vars": {"secret": "s"}}]}}]},
    }
    out = observability.scrub(event)
    assert out["request"] == {"method": "GET", "url": "https://api.example/x"}
    assert "user" not in out and "vars" not in out["exception"]["values"][0]["stacktrace"]["frames"][0]


def test_a_captured_error_carries_no_personal_data(monkeypatch):
    transport = _Capture()
    monkeypatch.setattr(sentry_sdk, "init", lambda **kw: sentry_sdk.api.init(**kw, transport=transport))
    try:
        assert observability.init_sentry("https://public@o0.ingest.example/1", "test", 0.0) is True
        app = FastAPI()

        @app.post("/boom")
        async def boom(request: Request):
            secret_local = "do-not-send"  # noqa: F841
            raise RuntimeError("boom")

        client = TestClient(app, raise_server_exceptions=False)
        r = client.post(f"/boom?search={MARKER}", json={"email": "a@b.c"},
                        headers={"Authorization": "Bearer t", "X-Forwarded-For": "203.0.113.7"},
                        cookies={"session": "s"})
        assert r.status_code == 500
        sentry_sdk.flush()
    finally:
        sentry_sdk.get_client().close()
    assert transport.events, "the error was not captured"
    # Source context lines are this file's code, not request data; drop them before searching.
    for event in transport.events:
        for frame in observability._frames(event):
            for key in ("pre_context", "context_line", "post_context"):
                frame.pop(key, None)
    text = str(transport.events)
    for leaked in (MARKER, "a@b.c", "Bearer", "203.0.113.7", "session", "do-not-send"):
        assert leaked not in text, leaked
    event = transport.events[0]
    assert set(event.get("request", {})) <= {"method", "url"} and "user" not in event
    for layout in _server_layout():
        assert layout not in text, layout
    assert "sys.argv" not in text


def test_scrub_leaves_no_server_paths_or_command_line():
    event = {
        "exception": {"values": [
            {"type": "KeyError", "stacktrace": {"frames": [
                {"module": "starlette.routing", "function": "handle", "filename": "starlette/routing.py",
                 "abs_path": "/app/.venv/lib/python3.12/site-packages/starlette/routing.py"},
                {"module": "app.api.v1.routes", "function": "get_route", "filename": "app/api/v1/routes.py",
                 "abs_path": "/app/app/api/v1/routes.py"},
            ]}},
            {"type": "RuntimeError", "stacktrace": {"frames": [
                {"module": "__main__", "function": "<module>", "filename": "/srv/deploy/run_once.py",
                 "abs_path": "/srv/deploy/run_once.py"},
                {"function": "f", "abs_path": "C:\\deploy\\svc\\job.py"},
            ]}},
        ]},
        "threads": {"values": [{"stacktrace": {"frames": [
            {"module": "threading", "function": "run", "filename": "threading.py",
             "abs_path": "/usr/local/lib/python3.12/threading.py"}]}}]},
        "extra": {"sys.argv": ["/app/.venv/bin/uvicorn", "app.main:app", "--host", "0.0.0.0"], "kept": 1},
        "contexts": {"runtime": {"name": "CPython", "version": "3.12.13"}},
        "server_name": "a1b2c3d4e5f6",
    }
    out = observability.scrub(event)
    text = str(out)
    for leaked in ("/app", "/srv", "/usr", "C:", "deploy", "uvicorn", "0.0.0.0", "sys.argv"):
        assert leaked not in text, leaked
    first, second = (v["stacktrace"]["frames"] for v in out["exception"]["values"])
    assert [(f["filename"], f["abs_path"]) for f in first] == [
        ("starlette/routing.py", "starlette/routing.py"), ("app/api/v1/routes.py", "app/api/v1/routes.py")]
    assert second[0]["filename"] == second[0]["abs_path"] == "run_once.py" and second[0]["module"] == "__main__"
    assert second[1] == {"function": "f", "abs_path": "job.py"}
    assert out["extra"] == {"kept": 1} and out["server_name"] == "a1b2c3d4e5f6"


def test_scrub_span_drops_who_and_what():
    span = {"name": "/x", "attributes": {
        "url.full": "https://api.example/x?search=private", "url.query": "search=private",
        "http.request.header.authorization": "Bearer t", "user_agent.original": "Mozilla", "client.address": "1.2.3.4",
        "db.query.parameter.0": "private", "http.route": "/x", "http.request.method": "GET"}}
    attrs = observability.scrub_span(span)["attributes"]
    assert attrs == {"url.full": "https://api.example/x", "http.route": "/x", "http.request.method": "GET"}


def test_scrub_span_drops_command_line_and_server_paths():
    span = {"name": "/x", "attributes": {
        "process.command_args": ["/app/.venv/bin/uvicorn", "app.main:app"], "code.file.path": "/srv/deploy/run_once.py",
        "code.filepath": "app/api/v1/routes.py", "code.function.name": "get_route"}}
    attrs = observability.scrub_span(span)["attributes"]
    assert attrs == {"code.file.path": "run_once.py", "code.filepath": "app/api/v1/routes.py",
                     "code.function.name": "get_route"}


def test_a_traced_request_carries_no_personal_data(monkeypatch):
    transport = _Capture()
    spans = []
    transport.capture_envelope = lambda envelope: spans.extend(
        item.payload.json for item in envelope.items if item.type == "span")
    monkeypatch.setattr(sentry_sdk, "init", lambda **kw: sentry_sdk.api.init(**kw, transport=transport))
    try:
        observability.init_sentry("https://public@o0.ingest.example/1", "test", 1.0)
        app = FastAPI()

        @app.get("/ok")
        async def ok():
            return {"ok": True}

        TestClient(app).get(f"/ok?search={MARKER}", headers={"Authorization": "Bearer t",
                                                          "X-Forwarded-For": "203.0.113.7", "User-Agent": "Agent/9"},
                            cookies={"session": "s"})
        sentry_sdk.flush()
    finally:
        sentry_sdk.get_client().close()
    assert spans, "the request was not traced"
    text = str(spans)
    for leaked in (MARKER, "Bearer", "203.0.113.7", "session", "Agent/9", "process.command_args", *_server_layout()):
        assert leaked not in text, leaked


def test_the_api_engine_hides_bound_parameters():
    from app.db.session import engine

    assert engine.sync_engine.hide_parameters is True
