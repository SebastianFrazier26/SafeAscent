"""Sentry (2026-12-21): off without a DSN, and no personal data in what it would send."""

import sentry_sdk
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sentry_sdk.transport import Transport

from app import observability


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
        r = client.post("/boom?search=private", json={"email": "a@b.c"},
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
    for leaked in ("private", "a@b.c", "Bearer", "203.0.113.7", "session", "do-not-send"):
        assert leaked not in text, leaked
    event = transport.events[0]
    assert set(event.get("request", {})) <= {"method", "url"} and "user" not in event
