"""Nightly forecast fetch (spec 2026-12-22 §5). Never calls Open-Meteo: every request goes to an
httpx.MockTransport."""

import asyncio
from datetime import date, timedelta

import httpx
import pytest

from app.pipelines.forecast import (EXTRA_VARS, FORECAST_VARS, BudgetExceeded, ForecastClient, ForecastError,
                                    UnitBucket, batches, choose_tier, extra_rows, fetch_all, units_for)
from app.pipelines.open_meteo import DAILY_VARS, Location
from app.pipelines.validate import ValidationReport

D0 = date(2026, 7, 4)
DEN = Location(4023947, 40.2, -105.3, "America/Denver")
DEN2 = Location(4023948, 40.2, -105.2, "America/Denver")
LA = Location(3404816, 34.0, -118.4, "America/Los_Angeles")


def body_for(params, **override):
    start, end = date.fromisoformat(params["start_date"]), date.fromisoformat(params["end_date"])
    days = [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]
    n = len(days)
    daily = {"time": days, "temperature_2m_max": [20.0] * n, "temperature_2m_min": [8.0] * n,
             "precipitation_sum": [0.0] * n, "snowfall_sum": [0.0] * n, "wind_speed_10m_max": [4.0] * n,
             "wind_gusts_10m_max": [8.0] * n, "rain_sum": [0.0] * n, "weather_code": [1] * n,
             "precipitation_probability_max": [10] * n}
    daily.update(override)
    lats = params["latitude"].split(",")
    items = [{"latitude": float(lat), "longitude": 0.0, "timezone": params["timezone"], "daily": daily} for lat in lats]
    return items if len(items) > 1 else items[0]


def transport(handler_log, status_seq=None, **override):
    statuses = list(status_seq or [])

    def handler(request: httpx.Request) -> httpx.Response:
        handler_log.append(request)
        if statuses:
            code = statuses.pop(0)
            if code != 200:
                return httpx.Response(code, json={"reason": "nope"})
        return httpx.Response(200, json=body_for(dict(request.url.params), **override))

    return httpx.MockTransport(handler)


async def _nosleep(_):
    return None


def test_one_call_per_cell_for_nine_vars_and_eight_days():
    assert len(FORECAST_VARS) == 9 and set(DAILY_VARS) < set(FORECAST_VARS)
    assert units_for(4600) == 4600 and units_for(10, n_vars=11) == 20


CAPS = dict(night_cap=30_000, paid_month_cap=900_000, free_day_cap=9_000, free_month_cap=270_000)


def test_free_tier_first_then_paid_then_refuse():
    assert choose_tier(4600, {}, has_free=True, has_paid=True, **CAPS) == "free"
    # Tonight would pass the free day cap: the paid key takes it.
    assert choose_tier(4600, {"free": (5000.0, 5000.0)}, has_free=True, has_paid=True, **CAPS) == "paid"
    # The free month is nearly spent.
    assert choose_tier(4600, {"free": (0.0, 268_000.0)}, has_free=True, has_paid=True, **CAPS) == "paid"
    assert choose_tier(4600, {}, has_free=False, has_paid=True, **CAPS) == "paid"
    with pytest.raises(BudgetExceeded, match="no paid key"):
        choose_tier(4600, {"free": (0.0, 268_000.0)}, has_free=True, has_paid=False, **CAPS)
    with pytest.raises(BudgetExceeded):
        choose_tier(4600, {"paid": (0.0, 899_000.0)}, has_free=False, has_paid=True, **CAPS)
    with pytest.raises(BudgetExceeded):
        choose_tier(31_000, {}, has_free=True, has_paid=True, **CAPS)


def test_no_key_refuses_unless_public_allowed():
    with pytest.raises(ForecastError):
        ForecastClient(None)
    asyncio.run(ForecastClient(None, allow_public=True).aclose())


def test_batches_split_by_timezone():
    cells = [DEN, LA, DEN2]
    assert [[c.grid_bucket for c in b] for b in batches(cells, size=1)] == [[DEN.grid_bucket], [DEN2.grid_bucket],
                                                                           [LA.grid_bucket]]
    assert {len(b) for b in batches(cells)} == {1, 2}


def test_fetch_asks_for_yesterday_through_day_six_in_local_time_with_the_key():
    log = []

    async def go():
        c = ForecastClient("k-secret", transport=transport(log), sleep=_nosleep)
        try:
            return await c.fetch([DEN, DEN2], D0)
        finally:
            await c.aclose()

    out = asyncio.run(go())
    p = dict(log[0].url.params)
    assert p["start_date"] == "2026-07-03" and p["end_date"] == "2026-07-10" and p["timezone"] == "America/Denver"
    assert p["wind_speed_unit"] == "ms" and p["daily"].split(",") == list(FORECAST_VARS) and p["apikey"] == "k-secret"
    assert log[0].url.host == "customer-api.open-meteo.com"
    assert len(out) == 2 and len(out[0].daily.time) == 8


def test_retries_then_scrubs_the_key_from_errors():
    log = []

    async def go(seq):
        c = ForecastClient("k-secret", transport=transport(log, seq), sleep=_nosleep, max_retries=2)
        try:
            return await c.fetch([DEN], D0)
        finally:
            await c.aclose()

    assert len(asyncio.run(go([429, 503, 200]))) == 1
    with pytest.raises(ForecastError) as err:
        asyncio.run(go([400]))
    assert "k-secret" not in str(err.value)


def test_mixed_timezones_in_one_request_refuse():
    async def go():
        c = ForecastClient("k", transport=transport([]), sleep=_nosleep)
        try:
            await c.fetch([DEN, LA], D0)
        finally:
            await c.aclose()

    with pytest.raises(ValueError):
        asyncio.run(go())


def test_extras_out_of_range_drop_only_that_field():
    from app.pipelines.forecast import ForecastResponse

    params = {"start_date": "2026-07-03", "end_date": "2026-07-04", "latitude": "40.2", "timezone": "America/Denver"}
    resp = ForecastResponse.model_validate(body_for(params, weather_code=[95, 300], rain_sum=[-1.0, 4.0]))
    report = ValidationReport(source="t")
    rows = extra_rows(DEN, resp, report)
    assert [(r.rain_mm, r.weather_code) for r in rows] == [(None, 95), (4.0, None)]
    assert len(report.issues) == 2 and set(EXTRA_VARS) == {"rain_sum", "weather_code", "precipitation_probability_max"}


def test_fetch_all_writes_per_batch_and_marks_failed_batches():
    log, written = [], []

    def handler(request):
        log.append(request)
        if request.url.params["timezone"] == "America/Los_Angeles":
            return httpx.Response(500, json={})
        return httpx.Response(200, json=body_for(dict(request.url.params)))

    async def write(days, extras):
        written.append((len(days), len(extras)))
        return len(days)

    async def go():
        c = ForecastClient("k", transport=httpx.MockTransport(handler), sleep=_nosleep, max_retries=1)
        try:
            return await fetch_all(c, [DEN, DEN2, LA], D0, bucket=UnitBucket(600, sleep=_nosleep), write=write,
                                   report=ValidationReport(source="t"))
        finally:
            await c.aclose()

    out = asyncio.run(go())
    assert out.ok == {(DEN.grid_bucket, DEN.tz), (DEN2.grid_bucket, DEN2.tz)}
    assert set(out.failed) == {(LA.grid_bucket, LA.tz)} and out.units == 3
    assert written == [(16, 16)] and out.rows == 16


def test_unit_bucket_waits_when_the_minute_is_spent():
    t = [0.0]
    slept = []

    async def sleep(s):
        slept.append(s)
        t[0] += s

    async def go():
        b = UnitBucket(60, clock=lambda: t[0], sleep=sleep)
        await b.take(60)
        await b.take(30)

    asyncio.run(go())
    assert slept and sum(slept) == pytest.approx(30.0)
    with pytest.raises(ValueError):
        asyncio.run(UnitBucket(10).take(11))


def test_writes_are_serialized_while_fetches_overlap():
    cells = [Location(4023947 + i, 40.2, -105.3 + i / 10, "America/Denver") for i in range(8)]
    active = {"now": 0, "max": 0}

    async def write(days, extras):
        active["now"] += 1
        active["max"] = max(active["max"], active["now"])
        await asyncio.sleep(0.01)
        active["now"] -= 1
        return len(days)

    async def go():
        c = ForecastClient("k", transport=transport([]), sleep=_nosleep)
        try:
            return await fetch_all(c, cells, D0, bucket=UnitBucket(600, sleep=_nosleep), write=write,
                                   report=ValidationReport(source="t"), max_in_flight=4, batch_size=1)
        finally:
            await c.aclose()

    out = asyncio.run(go())
    assert len(out.ok) == 8 and out.units == 8 and active["max"] == 1
