"""Nightly Open-Meteo Forecast fetch for daily scores (spec 2026-12-22 §5): yesterday plus 7 days per
(grid_bucket, tz) cell, async, rate-limited by units per minute, behind a monthly and a nightly unit
budget. Core weather goes through cell_conditions' validator and upsert (era5 > stopgap > forecast
holds); rain, weather code and precipitation probability go to forecast_cell_extras.

As in the archive client, httpx errors carry the URL and so the key: every failure becomes a
ForecastError with a clean message, and nothing logs a request URL."""

from __future__ import annotations

import asyncio
import math
import time
import uuid
from collections import defaultdict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Literal

import httpx
from pydantic import ValidationError, model_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.pipelines.cell_conditions import DayRow, day_rows
from app.pipelines.open_meteo import DAILY_VARS, DailyBlock, Location, LocationResponse, RETRY_STATUSES, _APIKEY_IN_TEXT
from app.pipelines.validate import Issue, ValidationReport

EXTRA_VARS: tuple[str, ...] = ("rain_sum", "weather_code", "precipitation_probability_max")
FORECAST_VARS: tuple[str, ...] = DAILY_VARS + EXTRA_VARS
FORECAST_DAYS = 7
PAST_DAYS = 1
FORECAST_MODEL = "best_match"
SOURCE = "open_meteo_forecast"
PUBLIC_URL = "https://api.open-meteo.com/v1/forecast"
CUSTOMER_URL = "https://customer-api.open-meteo.com/v1/forecast"
BATCH_LOCATIONS = 50
MAX_IN_FLIGHT = 4


class ForecastError(Exception):
    pass


class BudgetExceeded(ForecastError):
    pass


class ForecastDaily(DailyBlock):
    rain_sum: list[float | None]
    weather_code: list[float | None]
    precipitation_probability_max: list[float | None]

    @model_validator(mode="after")
    def _extras_same_length(self) -> ForecastDaily:
        n = len(self.time)
        for var in EXTRA_VARS:
            if len(getattr(self, var)) != n:
                raise ValueError(f"{var} length {len(getattr(self, var))} != time length {n}")
        return self


class ForecastResponse(LocationResponse):
    daily: ForecastDaily


def units_for(n_locations: int, n_vars: int = len(FORECAST_VARS), n_days: int = FORECAST_DAYS + PAST_DAYS) -> int:
    # The archive client's ceiling formula: Open-Meteo bills fractionally, so this over-estimates and a
    # cap stops early, never late.
    return n_locations * math.ceil(n_vars / 10) * math.ceil(n_days / 14)


Tier = Literal["free", "paid"]


def choose_tier(planned: int, spent: Mapping[str, tuple[float, float]], *, has_free: bool, has_paid: bool,
                night_cap: int, paid_month_cap: int, free_day_cap: int, free_month_cap: int) -> Tier:
    """Owner Q9: the free host while tonight fits its day and month caps, else the paid key while it fits
    the paid monthly cap. `spent[tier]` is (units today, units this month). Raises when neither fits."""
    if planned > night_cap:
        raise BudgetExceeded(f"planned {planned} units exceeds the nightly cap {night_cap}")
    f_day, f_month = spent.get("free", (0.0, 0.0))
    if has_free and f_day + planned <= free_day_cap and f_month + planned <= free_month_cap:
        return "free"
    p_month = spent.get("paid", (0.0, 0.0))[1]
    if has_paid and p_month + planned <= paid_month_cap:
        return "paid"
    raise BudgetExceeded(f"planned {planned} units fits neither the free caps ({f_day:.0f}/{free_day_cap} today, "
                         f"{f_month:.0f}/{free_month_cap} this month) nor the paid cap ({p_month:.0f}/{paid_month_cap})"
                         + ("" if has_paid else "; no paid key configured"))


class UnitBucket:
    """Token bucket in Open-Meteo units per minute, so a run stays under the plan's minutely limit."""

    def __init__(self, per_minute: int, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        if per_minute <= 0:
            raise ValueError("per_minute must be > 0")
        self._rate = per_minute / 60.0
        self._cap = float(per_minute)
        self._tokens = float(per_minute)
        self._clock = clock
        self._sleep = sleep
        self._last = clock()
        self._lock = asyncio.Lock()

    async def take(self, units: int) -> None:
        if units > self._cap:
            raise ValueError(f"one request of {units} units exceeds the per-minute budget {self._cap:.0f}")
        async with self._lock:
            while True:
                now = self._clock()
                self._tokens = min(self._cap, self._tokens + (now - self._last) * self._rate)
                self._last = now
                if self._tokens >= units:
                    self._tokens -= units
                    return
                await self._sleep((units - self._tokens) / self._rate)


class ForecastClient:
    """With no key it refuses unless allow_public (the free host is non-commercial only); an
    httpx.MockTransport is exempt because it never leaves the process."""

    def __init__(self, api_key: str | None, *, transport: httpx.AsyncBaseTransport | None = None,
                 allow_public: bool = False, max_retries: int = 4,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        key = (api_key or "").strip() or None
        if key is None and not allow_public and not isinstance(transport, httpx.MockTransport):
            raise ForecastError("OPEN_METEO_API_KEY is not set and the public forecast host is not allowed")
        self._key = key
        self._url = CUSTOMER_URL if key else PUBLIC_URL
        self._client = httpx.AsyncClient(transport=transport, timeout=60.0)
        self._max_retries = max_retries
        self._sleep = sleep

    async def aclose(self) -> None:
        await self._client.aclose()

    async def fetch(self, locations: Sequence[Location], d0: date) -> list[ForecastResponse]:
        zones = {loc.tz for loc in locations}
        if len(zones) != 1:
            raise ValueError(f"one request covers exactly one timezone, got {sorted(zones)}")
        start, end = d0 - timedelta(days=PAST_DAYS), d0 + timedelta(days=FORECAST_DAYS - 1)
        params = {
            "latitude": ",".join(f"{loc.lat:.1f}" for loc in locations),
            "longitude": ",".join(f"{loc.lon:.1f}" for loc in locations),
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "daily": ",".join(FORECAST_VARS),
            "timezone": zones.pop(),
            "wind_speed_unit": "ms",
        }
        if self._key:
            params["apikey"] = self._key
        for attempt in range(self._max_retries + 1):
            last_try = attempt == self._max_retries
            try:
                response = await self._client.get(self._url, params=params)
            except httpx.TransportError as exc:
                if last_try:
                    raise ForecastError(f"transport error: {type(exc).__name__} after {attempt + 1} attempts") from None
                await self._sleep(5.0 * 2**attempt)
                continue
            except httpx.HTTPError as exc:
                raise ForecastError(f"request error: {type(exc).__name__}") from None
            if response.status_code in RETRY_STATUSES and not last_try:
                await self._sleep(5.0 * 2**attempt)
                continue
            if response.status_code != 200:
                raise ForecastError(self._scrub(f"HTTP {response.status_code}"))
            return self._parse(response, len(locations), start, end)
        raise AssertionError("unreachable: the last attempt always returns or raises")

    def _scrub(self, message: str) -> str:
        message = _APIKEY_IN_TEXT.sub(r"\1***", message)
        return message.replace(self._key, "***") if self._key else message

    @staticmethod
    def _parse(response: httpx.Response, expected: int, start: date, end: date) -> list[ForecastResponse]:
        try:
            body = response.json()
        except ValueError:
            raise ForecastError("non-JSON response body") from None
        items = body if isinstance(body, list) else [body]
        if len(items) != expected:
            raise ForecastError(f"expected {expected} locations, got {len(items)}")
        try:
            parsed = [ForecastResponse.model_validate(item) for item in items]
        except ValidationError as exc:
            first = exc.errors()[0]
            raise ForecastError(f"invalid response at {'.'.join(str(p) for p in first['loc'])}: {first['msg']}") from None
        for item in parsed:
            days = item.daily.time
            if any(d < start or d > end for d in days) or any(a >= b for a, b in zip(days, days[1:])):
                raise ForecastError(f"daily.time outside {start}..{end} or not strictly increasing")
        return parsed


@dataclass(frozen=True)
class ExtraRow:
    grid_bucket: int
    tz: str
    date: date
    rain_mm: float | None
    weather_code: int | None
    precip_prob_max: int | None
    elevation_m: float | None = None


def _bounded(v: float | None, lo: float, hi: float, ref: str, name: str, report: ValidationReport) -> float | None:
    if v is None:
        return None
    if not (lo <= v <= hi):
        # Only this field is dropped (recorded, not counted as a row): the day's core weather passed its own validator.
        report.issues.append(Issue(ref, f"extra_{name}_out_of_range", {"value": v}))
        return None
    return v


def extra_rows(loc: Location, response: ForecastResponse, report: ValidationReport) -> list[ExtraRow]:
    d = response.daily
    if response.timezone != loc.tz:
        return []
    out: list[ExtraRow] = []
    for i, day in enumerate(d.time):
        ref = f"{loc.grid_bucket}:{loc.tz}:{day.isoformat()}"
        rain = _bounded(d.rain_sum[i], 0.0, 500.0, ref, "rain", report)
        code = _bounded(d.weather_code[i], 0.0, 99.0, ref, "code", report)
        prob = _bounded(d.precipitation_probability_max[i], 0.0, 100.0, ref, "prob", report)
        out.append(ExtraRow(loc.grid_bucket, loc.tz, day, rain, None if code is None else int(code),
                            None if prob is None else int(round(prob)), response.elevation))
    return out


EXTRAS_SQL = text(
    "INSERT INTO forecast_cell_extras (grid_bucket, tz, date, rain_mm, weather_code, precip_prob_max, elevation_m, "
    "run_id, fetched_at) SELECT b, t, d, r, c, p, e, :run_id, now() FROM unnest(CAST(:b AS integer[]), "
    "CAST(:t AS text[]), CAST(:d AS date[]), CAST(:r AS real[]), CAST(:c AS smallint[]), CAST(:p AS smallint[]), "
    "CAST(:e AS real[])) AS x(b, t, d, r, c, p, e) "
    "ON CONFLICT (grid_bucket, tz, date) DO UPDATE SET rain_mm = EXCLUDED.rain_mm, "
    "weather_code = EXCLUDED.weather_code, precip_prob_max = EXCLUDED.precip_prob_max, "
    "elevation_m = EXCLUDED.elevation_m, run_id = EXCLUDED.run_id, fetched_at = now()")


async def upsert_extras(conn: AsyncConnection, rows: Sequence[ExtraRow], *, run_id: uuid.UUID) -> None:
    if not rows:
        return
    await conn.execute(EXTRAS_SQL, {
        "run_id": run_id, "b": [r.grid_bucket for r in rows], "t": [r.tz for r in rows],
        "d": [r.date for r in rows], "r": [r.rain_mm for r in rows], "c": [r.weather_code for r in rows],
        "p": [r.precip_prob_max for r in rows], "e": [r.elevation_m for r in rows]})


@dataclass
class FetchOutcome:
    ok: set[tuple[int, str]] = field(default_factory=set)
    failed: dict[tuple[int, str], str] = field(default_factory=dict)
    units: int = 0
    rows: int = 0


def batches(cells: Sequence[Location], size: int = BATCH_LOCATIONS) -> list[list[Location]]:
    by_tz: dict[str, list[Location]] = defaultdict(list)
    for c in cells:
        by_tz[c.tz].append(c)
    out: list[list[Location]] = []
    for tz in sorted(by_tz):
        locs = sorted(by_tz[tz], key=lambda c: c.grid_bucket)
        out.extend(locs[i:i + size] for i in range(0, len(locs), size))
    return out


Writer = Callable[[Sequence[DayRow], Sequence[ExtraRow]], Awaitable[int]]


async def fetch_all(client: ForecastClient, cells: Sequence[Location], d0: date, *, bucket: UnitBucket,
                    write: Writer, report: ValidationReport, max_in_flight: int = MAX_IN_FLIGHT,
                    batch_size: int = BATCH_LOCATIONS) -> FetchOutcome:
    """Fetches every cell and hands each batch's validated rows to `write` (one transaction per batch, the
    caller's). A batch that fails to fetch, parse or write marks its cells failed and the run goes on.
    Units count every request sent, retries excluded (Open-Meteo bills the successful call)."""
    outcome = FetchOutcome()
    sem = asyncio.Semaphore(max_in_flight)
    # Fetches overlap, writes do not: one write transaction at a time keeps the job inside the scorer role's
    # connection limit (lock connection + one writer), whatever max_in_flight is.
    write_lock = asyncio.Lock()

    async def one(batch: list[Location]) -> None:
        keys = [(c.grid_bucket, c.tz) for c in batch]
        async with sem:
            n_units = units_for(len(batch))
            await bucket.take(n_units)
            outcome.units += n_units
            try:
                responses = await client.fetch(batch, d0)
                days: list[DayRow] = []
                extras: list[ExtraRow] = []
                cell_ok: list[tuple[int, str]] = []
                for loc, resp in zip(batch, responses):
                    rows = day_rows(loc.grid_bucket, loc.tz, resp, today=d0, origin="forecast_api",
                                    model=FORECAST_MODEL, source=SOURCE, report=report)
                    if not rows:
                        outcome.failed[(loc.grid_bucket, loc.tz)] = "no_valid_days"
                        continue
                    days.extend(rows)
                    extras.extend(extra_rows(loc, resp, report))
                    cell_ok.append((loc.grid_bucket, loc.tz))
                async with write_lock:
                    outcome.rows += await write(days, extras)
                outcome.ok.update(cell_ok)
            except ForecastError as exc:
                for k in keys:
                    outcome.failed[k] = str(exc)

    await asyncio.gather(*(one(b) for b in batches(cells, batch_size)))
    return outcome

