"""Owner ruling 2026-12-22: bulk listing closed, only what the pages need, with per-IP rate limits."""

import asyncio
import re
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from app import ratelimit
from app.api.v1.search import contains_pattern
from tests.pgtest import run_sql
from tests.test_model_scores_api import JULY

FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "src"


def _limited_app(clock, hops=0):
    inner = Starlette(routes=[Route("/api/v1/{path:path}", lambda r: PlainTextResponse("ok")),
                              Route("/health", lambda r: PlainTextResponse("ok"))])
    return ratelimit.RateLimitMiddleware(inner, api_prefix="/api/v1", trusted_hops=hops,
                                         store=ratelimit.MemoryStore(), clock=clock)


def test_limit_then_429_with_retry_after_then_next_window():
    now = [600.0]
    client = TestClient(_limited_app(lambda: now[0]))
    for _ in range(ratelimit.MAP.limit):
        assert client.get("/api/v1/mp-routes/map-with-safety").status_code == 200
    r = client.get("/api/v1/mp-routes/map-with-safety")
    assert r.status_code == 429 and r.headers["retry-after"] == "60" and r.json() == {"detail": "Too many requests"}
    # Other rule classes keep their own budget; /health is never limited.
    assert client.get("/api/v1/mp-routes/7/forecast").status_code == 200
    assert client.get("/health").status_code == 200
    now[0] = 659.5
    assert client.get("/api/v1/mp-routes/map-with-safety").headers["retry-after"] == "1"
    now[0] = 660.0
    assert client.get("/api/v1/mp-routes/map-with-safety").status_code == 200


def test_rules_by_path():
    assert ratelimit.rule_for("/api/v1/mp-routes/map", "/api/v1") is ratelimit.MAP
    assert ratelimit.rule_for("/api/v1/mp-routes/map-with-safety/compact", "/api/v1") is ratelimit.MAP
    assert ratelimit.rule_for("/api/v1/mp-routes", "/api/v1") is ratelimit.SEARCH
    assert ratelimit.rule_for("/api/v1/locations/", "/api/v1") is ratelimit.SEARCH
    assert ratelimit.rule_for("/api/v1/mp-routes/7/accidents", "/api/v1") is ratelimit.DEFAULT
    assert ratelimit.rule_for("/api/v1/health", "/api/v1") is None
    assert ratelimit.rule_for("/health/worker", "/api/v1") is None


def test_client_ip_reads_only_the_trusted_hop():
    scope = {"client": ("10.0.0.9", 1234), "headers": [(b"x-forwarded-for", b"6.6.6.6, 203.0.113.7")]}
    assert ratelimit.client_ip(scope, 0) == "10.0.0.9"  # no proxy trusted: the header is ignored
    assert ratelimit.client_ip(scope, 1) == "203.0.113.7"  # the spoofable left entry is never read
    assert ratelimit.client_ip(scope, 3) == "10.0.0.9"  # fewer hops than trusted: the peer
    assert ratelimit.client_ip({"client": None, "headers": []}, 1) == "unknown"


def test_spoofed_forwarded_for_does_not_reset_the_budget():
    client = TestClient(_limited_app(lambda: 600.0, hops=1))
    for i in range(ratelimit.MAP.limit):
        client.get("/api/v1/mp-routes/map", headers={"X-Forwarded-For": f"1.1.1.{i}, 203.0.113.7"})
    r = client.get("/api/v1/mp-routes/map", headers={"X-Forwarded-For": "9.9.9.9, 203.0.113.7"})
    assert r.status_code == 429


def test_redis_failure_falls_back_to_a_local_count_and_backs_off():
    class Broken:
        calls = 0

        def pipeline(self, transaction=True):
            Broken.calls += 1
            raise ConnectionError("down")

    store = ratelimit.RedisStore(Broken(), fallback=ratelimit.MemoryStore(), clock=lambda: 0.0)

    async def go():
        return [await store.hit("k", 60) for _ in range(3)]

    assert asyncio.run(go()) == [1, 2, 3]
    assert Broken.calls == 1


def test_redis_store_counts_with_expiry():
    import fakeredis

    fake = fakeredis.FakeAsyncRedis()
    store = ratelimit.RedisStore(fake, fallback=ratelimit.MemoryStore())

    async def go():
        counts = [await store.hit("rl:x", 65) for _ in range(2)]
        return counts, await fake.ttl("rl:x")

    counts, ttl = asyncio.run(go())
    assert counts == [1, 2] and 0 < ttl <= 65


def test_the_app_returns_429(test_client):
    for _ in range(ratelimit.DEFAULT.limit):
        test_client.get("/api/v1/predict-nothing")
    assert test_client.get("/api/v1/predict-nothing").status_code == 429


@pytest.mark.parametrize("path", ["/api/v1/accidents", "/api/v1/accidents/1", "/api/v1/locations/1"])
def test_bulk_listing_routes_are_gone(test_client, path):
    assert test_client.get(path).status_code == 404


@pytest.mark.parametrize("params", [{}, {"search": "a"}, {"search": "ab", "limit": 21}, {"search": "x" * 101}])
@pytest.mark.parametrize("path", ["/api/v1/mp-routes", "/api/v1/locations"])
def test_search_needs_a_term_and_a_small_limit(test_client, path, params):
    assert test_client.get(path, params=params).status_code == 422


def test_like_wildcards_in_the_term_are_literal():
    assert contains_pattern(" 50%_a\\b ") == "%50\\%\\_a\\\\b%"


def test_search_matches_literally(test_client, seeded_scores):
    run_sql(seeded_scores.db, "INSERT INTO mp_routes (mp_route_id, name, location_id, type) VALUES "
                              "(900000050, '100% Pure', 900000110, 'Sport')")
    names = [r["name"] for r in test_client.get("/api/v1/mp-routes", params={"search": "0% p"}).json()["data"]]
    assert names == ["100% Pure"]
    # Without escaping, '%' would match every route containing 'fixture r'.
    assert test_client.get("/api/v1/mp-routes", params={"search": "%ure r"}).json()["data"] == []
    body = test_client.get("/api/v1/mp-routes", params={"search": "fixture route"}).json()
    assert body["total"] == len(body["data"]) == 3
    locs = test_client.get("/api/v1/locations", params={"search": "crag"}).json()
    assert [loc["name"] for loc in locs["data"]] == ["Fixture Crag"] and locs["data"][0]["route_count"] == 4


def test_every_frontend_api_path_is_still_served(test_client, seeded_scores, monkeypatch):
    """Each path the pages call (read from frontend/src) answers, i.e. is not a removed route."""
    monkeypatch.setattr("app.services.elevation_service.fetch_elevation", lambda lat, lon: None)
    monkeypatch.setattr("app.services.weather_service.fetch_current_weather_pattern", lambda **_: None)
    source = "\n".join(p.read_text() for p in FRONTEND.rglob("*") if p.suffix in {".js", ".jsx", ".ts", ".tsx"}
                       and ".test." not in p.name)
    called = set(re.findall(r"API_BASE(?:_URL)?\}(/[a-z\-/${}A-Za-z]+)", source))
    assert {"/mp-routes", "/locations", "/mp-routes/map-with-safety", "/mp-routes/${routeId}/accidents"} <= called
    route = "900000001"
    checks = {
        "/mp-routes": ("get", {"search": "fixture"}),
        "/locations": ("get", {"search": "fixture"}),
        "/mp-routes/map-with-safety": ("get", JULY),
        "/mp-routes/map": ("get", {}),
        "/mp-routes/${routeId}": ("get", {}),
        "/mp-routes/${routeId}/forecast": ("get", {"start_date": "2026-07-04"}),
        "/mp-routes/${routeId}/accidents": ("get", {}),
        "/mp-routes/${routeId}/risk-breakdown": ("get", JULY),
        "/mp-routes/${routeId}/ascent-analytics": ("get", {}),
    }
    for path in called:
        assert path in checks or path.endswith(("/time-of-day", "/historical-trends")), path
    for path, (method, params) in checks.items():
        r = getattr(test_client, method)("/api/v1" + path.replace("${routeId}", route), params=params)
        assert r.status_code == 200, (path, r.status_code)
    assert test_client.post(f"/api/v1/mp-routes/{route}/safety", params=JULY).status_code == 200
