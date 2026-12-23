"""The compact map payload (perf PR A, 2026-12-21): the same stored rows and unavailable/insufficient
rules as map-with-safety, with only the fields the map draws, cached per (version, date, season)."""

import asyncio
import gzip
import json
from datetime import date
from types import SimpleNamespace

import pytest

from app.services import map_payload, model_scores
from tests.pgtest import run_sql
from tests.test_no_fabricated_risk import stored

COMPACT = "/api/v1/mp-routes/map-with-safety/compact"
FULL = "/api/v1/mp-routes/map-with-safety"
JULY = {"target_date": "2026-07-04"}


@pytest.fixture(autouse=True)
def _empty_cache():
    map_payload.cache.clear()
    yield
    map_payload.cache.clear()


# The fixed dates below (JULY, 2026-01-10) must stay inside the 366-day bound whenever the suite runs.
PINNED_TODAY = date(2026, 7, 4)


@pytest.fixture(autouse=True)
def _pinned_today(monkeypatch):
    monkeypatch.setattr(map_payload, "today", lambda: PINNED_TODAY)


def _row(route_id: int) -> SimpleNamespace:
    return SimpleNamespace(mp_route_id=route_id, name=f"R{route_id}", latitude=40.0, longitude=-105.0,
                           grade="5.9", type="Trad", location_id=1)


def test_compact_safety_shapes():
    assert map_payload.compact_safety(None) is None
    assert map_payload.compact_safety(stored(percentile=24.96)) == {
        "risk_score": 25.0, "color_code": "yellow", "data_status": "ok", "confidence": "medium",
        "score_basis": "monthly"}
    assert map_payload.compact_safety(stored(insufficient=True)) == {
        "risk_score": None, "color_code": "gray", "data_status": "insufficient_data", "confidence": None,
        "score_basis": "monthly"}
    # A stored percentile of 0.0 is a real rank, never dropped as falsy.
    assert map_payload.compact_safety(stored(percentile=0.0))["risk_score"] == 0.0


def test_body_counts_missing_and_insufficient_apart():
    scores = {1: stored(1), 3: stored(3, insufficient=True)}
    body = json.loads(map_payload.build_body([_row(1), _row(2), _row(3)], scores, {"season": "rock"}))
    by_id = {r["mp_route_id"]: r["safety"] for r in body["routes"]}
    assert by_id[2] is None and by_id[3]["color_code"] == "gray" and by_id[1]["risk_score"] == 61.3
    assert body["meta"] == {"season": "rock", "total_routes": 3, "cached_routes": 2, "computed_routes": 0,
                            "missing_routes": 1, "insufficient_routes": 1}
    assert "location_id" not in body["routes"][0]


def test_etag_is_the_body_and_matches_lists_and_weak_tags():
    a, b = map_payload.pack(b'{"a":1}'), map_payload.pack(b'{"a":2}')
    assert a.etag != b.etag and a.etag == map_payload.pack(b'{"a":1}').etag
    assert gzip.decompress(a.gzipped) == b'{"a":1}'
    assert map_payload.etag_matches(f'"x", W/{a.etag}', a.etag)
    assert map_payload.etag_matches("*", a.etag)
    assert not map_payload.etag_matches(None, a.etag) and not map_payload.etag_matches(b.etag, a.etag)


def test_cache_builds_once_per_key_and_expires():
    now = [0.0]
    cache = map_payload.PayloadCache(ttl=10, max_entries=2, clock=lambda: now[0])
    builds: list[str] = []

    def builder(tag: str):
        async def build():
            builds.append(tag)
            await asyncio.sleep(0)
            return map_payload.pack(tag.encode())
        return build

    k1 = map_payload.MapKey("v1", date(2026, 7, 4), "rock")
    k2 = map_payload.MapKey("v1", date(2026, 7, 5), "rock")

    async def go():
        await asyncio.gather(*(cache.get_or_build(k1, builder("a")) for _ in range(5)))
        assert builds == ["a"]
        # A different day is a different key even in the same month: correct once scores are daily.
        await cache.get_or_build(k2, builder("b"))
        assert builds == ["a", "b"]
        now[0] = 11
        await cache.get_or_build(k1, builder("c"))
        assert builds == ["a", "b", "c"]
        await cache.get_or_build(map_payload.MapKey("v2", date(2026, 7, 4), "rock"), builder("d"))
        await cache.get_or_build(k2, builder("e"))  # evicted by the size bound
        assert builds == ["a", "b", "c", "d", "e"]

    asyncio.run(go())


def test_one_function_maps_a_date_to_its_stored_row():
    assert model_scores.stored_row_month(date(2026, 7, 31)) == 7


def _get(test_client, params, **headers):
    return test_client.get(COMPACT, params=params, headers=headers)


def test_compact_matches_the_full_payload(test_client, seeded_scores):
    full = test_client.get(FULL, params=JULY).json()
    r = _get(test_client, JULY, **{"Accept-Encoding": "gzip"})
    assert r.status_code == 200 and r.headers["content-encoding"] == "gzip"
    assert r.headers["cache-control"] == map_payload.CACHE_CONTROL and r.headers["etag"]
    body = r.json()  # httpx decodes the gzip
    assert body["meta"] == full["meta"]
    want = {x["mp_route_id"]: (x["name"], x["latitude"], x["longitude"], x["grade"], x["type"],
                               None if x["safety"] is None else
                               {k: x["safety"][k] for k in ("risk_score", "color_code", "data_status", "confidence",
                                                            "score_basis")})
            for x in full["routes"]}
    got = {x["mp_route_id"]: (x["name"], x["latitude"], x["longitude"], x["grade"], x["type"], x["safety"])
           for x in body["routes"]}
    assert got == want
    assert got[900000002][5]["confidence"] == "low" and got[900000003][5]["data_status"] == "insufficient_data"


def test_compact_without_gzip_and_revalidation(test_client, seeded_scores):
    r = _get(test_client, JULY, **{"Accept-Encoding": "identity"})
    assert r.status_code == 200 and "content-encoding" not in r.headers
    assert r.json()["meta"]["model_version"] == seeded_scores.version
    again = _get(test_client, JULY, **{"Accept-Encoding": "identity", "If-None-Match": r.headers["etag"]})
    assert again.status_code == 304 and again.headers["etag"] == r.headers["etag"] and again.content == b""


def test_compact_route_without_a_row_is_null_never_zero(test_client, seeded_scores):
    body = _get(test_client, {"target_date": "2026-01-10"}).json()
    by_id = {x["mp_route_id"]: x["safety"] for x in body["routes"]}
    assert by_id[900000001]["risk_score"] == 12.0
    assert by_id[900000002] is None and by_id[900000003] is None


def test_a_promotion_changes_the_payload_at_once(test_client, seeded_scores):
    before = _get(test_client, JULY)
    run_sql(seeded_scores.db, "UPDATE model.registry SET status = 'previous' WHERE status = 'active'")
    after = _get(test_client, JULY)
    assert after.headers["etag"] != before.headers["etag"]
    assert all(x["safety"] is None for x in after.json()["routes"])
    assert after.json()["meta"]["model_version"] is None
    assert _get(test_client, JULY, **{"If-None-Match": before.headers["etag"]}).status_code == 200


def test_compact_rejects_an_unknown_season(test_client):
    assert _get(test_client, {"season": "summer"}).status_code == 422


def test_full_payload_is_gzipped(test_client, seeded_scores):
    r = test_client.get(FULL, params=JULY, headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200 and r.headers["content-encoding"] == "gzip"


def test_locks_go_with_their_entries():
    now = [0.0]
    cache = map_payload.PayloadCache(ttl=10, max_entries=1, clock=lambda: now[0])
    k1 = map_payload.MapKey("v1", date(2026, 7, 4), "rock")
    k2 = map_payload.MapKey("v1", date(2026, 7, 5), "rock")

    async def ok():
        return map_payload.pack(b"{}")

    async def boom():
        raise RuntimeError("db down")

    async def go():
        await cache.get_or_build(k1, ok)
        await cache.get_or_build(k2, ok)  # evicts k1 (size bound)
        assert set(cache._locks) == {k2}
        with pytest.raises(RuntimeError):
            await cache.get_or_build(k1, boom)
        assert set(cache._locks) == {k2}  # a failed build leaves no lock behind
        now[0] = 11
        await cache.get_or_build(k1, ok)  # k2 expired and was evicted
        assert set(cache._locks) == {k1}

    asyncio.run(go())


@pytest.mark.parametrize("offset", [-367, 367])
def test_compact_refuses_dates_far_from_today(test_client, seeded_scores, offset):
    from datetime import timedelta

    far = (PINNED_TODAY + timedelta(days=offset)).isoformat()
    assert _get(test_client, {"target_date": far}).status_code == 422
    near = (PINNED_TODAY + timedelta(days=offset - (1 if offset > 0 else -1))).isoformat()
    assert _get(test_client, {"target_date": near}).status_code == 200


def test_gzip_and_identity_have_their_own_etags(test_client, seeded_scores):
    gz = _get(test_client, JULY, **{"Accept-Encoding": "gzip"})
    plain = _get(test_client, JULY, **{"Accept-Encoding": "identity"})
    assert gz.headers["etag"] != plain.headers["etag"] and gz.headers["etag"].endswith('-gz"')
    assert _get(test_client, JULY, **{"Accept-Encoding": "gzip", "If-None-Match": gz.headers["etag"]}).status_code == 304
    # A cached gzip validator never vouches for the identity bytes, nor the other way round.
    assert _get(test_client, JULY, **{"Accept-Encoding": "identity",
                                      "If-None-Match": gz.headers["etag"]}).status_code == 200
    assert _get(test_client, JULY, **{"Accept-Encoding": "gzip",
                                      "If-None-Match": plain.headers["etag"]}).status_code == 200
