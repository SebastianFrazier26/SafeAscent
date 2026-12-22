"""ERA5 archive fill per (grid_bucket, tz) series.

Each series keeps one contiguous ERA5 span [first_era5_date, last_era5_date]. Gaps before
the span are filled newest-first and gaps after it oldest-first, so the span stays
contiguous; a failed chunk blocks the rest of its group rather than leaving a hole. Resume
needs no log lookup: the next run recomputes the gaps from the span, so a unit is never
bought twice for the same day. Replacing stopgap rows is just the forward gap.

Whether a series is an incident series is recomputed from the accidents every run: a series
whose incident point moved away is an ordinary series again: its years before the 3-year window move to the
weather archive (owner ruling 2026-12-22), and it is never back-filled.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.pipelines import weather_archive
from app.pipelines.cell_conditions import DayRow, day_rows, upsert_rows
from app.pipelines.grid import bucket_center, grid_bucket_sql
from app.pipelines.ingest_log import RunStatus, finish_run, last_ok_rows_in, sha256_rows, start_run, write_quarantine
from app.pipelines.localday import INCIDENT_FROM_WHERE_SQL, INCIDENT_START
from app.pipelines.open_meteo import ARCHIVE_MODEL, DAILY_VARS, ArchiveClient, Location, LocationResponse, cost_units
from app.pipelines.pro_window import (
    Budget,
    Clock,
    ProWindow,
    paid_fetch,
    record_spend,
    units_spent,
    window_closed,
    window_lock,
)
from app.pipelines.validate import ValidationReport, batch_gate

SOURCE = "era5_fill"
PRUNE_SOURCE = "era5_prune"
MAX_INCIDENT_DROP = 0.10
# The range checks are physical limits, so more than 1% of one location's days in a chunk failing
# them points at a broken response rather than weather: the whole chunk is written nowhere.
MAX_QUARANTINE_SHARE = 0.01
ERA5_START = date(1940, 1, 1)
# Owner OQ2 (2026-10-01): incidents from 1990, and day offsets -6..0 make the first 1990
# incident's 7-day window complete only if the series starts six days earlier.
INCIDENT_START_DEFAULT = INCIDENT_START - timedelta(days=6)
ERA5_LAG_DAYS = 5
HISTORY_YEARS = 3

Direction = Literal["forward", "backward"]
Outcome = Literal["full", "pending", "trimmed"]


@dataclass(frozen=True)
class SeriesCoverage:
    grid_bucket: int
    tz: str
    first: date | None
    last: date | None
    incident: bool


@dataclass(frozen=True)
class Gap:
    grid_bucket: int
    tz: str
    start: date
    end: date
    direction: Direction


@dataclass(frozen=True)
class Chunk:
    tz: str
    buckets: tuple[int, ...]
    start: date
    end: date
    group: str
    direction: Direction = "forward"

    def units(self) -> int:
        return cost_units(len(self.buckets), len(DAILY_VARS), (self.end - self.start).days + 1)


def last_era5_day(today: date) -> date:
    return today - timedelta(days=ERA5_LAG_DAYS)


def history_start(today: date, history_years: int = HISTORY_YEARS) -> date:
    return date(today.year - history_years, 1, 1)


def series_gaps(
    coverage: Sequence[SeriesCoverage], *, today: date, incident_start: date, history_years: int = HISTORY_YEARS
) -> list[Gap]:
    end = last_era5_day(today)
    base = history_start(today, history_years)
    gaps: list[Gap] = []
    for s in coverage:
        need = min(incident_start, base) if s.incident else base
        if s.first is None or s.last is None:
            # D14: recent years first, then back from them; both halves stay adjacent to the
            # span whichever completes first, so the span stays contiguous.
            if base <= end:
                gaps.append(Gap(s.grid_bucket, s.tz, base, end, "forward"))
            if need < base:
                gaps.append(Gap(s.grid_bucket, s.tz, need, base - timedelta(days=1), "backward"))
            continue
        if need < s.first:
            gaps.append(Gap(s.grid_bucket, s.tz, need, s.first - timedelta(days=1), "backward"))
        if s.last < end:
            gaps.append(Gap(s.grid_bucket, s.tz, s.last + timedelta(days=1), end, "forward"))
    return gaps


def _blocks(start: date, end: date, direction: Direction, years: int) -> list[tuple[date, date]]:
    out: list[tuple[date, date]] = []
    if direction == "forward":
        s = start
        while s <= end:
            e = min(date(s.year + years - 1, 12, 31), end)
            out.append((s, e))
            s = e + timedelta(days=1)
    else:
        e = end
        while e >= start:
            s = max(date(e.year - years + 1, 1, 1), start)
            out.append((s, e))
            e = s - timedelta(days=1)
    return out


def plan_chunks(gaps: Sequence[Gap], *, batch: int, years_per_chunk: int) -> list[Chunk]:
    groups: dict[tuple[str, date, date, Direction], set[int]] = defaultdict(set)
    for g in gaps:
        groups[(g.tz, g.start, g.end, g.direction)].add(g.grid_bucket)
    chunks: list[Chunk] = []
    # D14: every forward group before any backward one, so a budget stop leaves recent years bought.
    for key in sorted(groups, key=lambda k: (k[3] != "forward", k)):
        tz, start, end, direction = key
        ordered = sorted(groups[key])
        for i in range(0, len(ordered), batch):
            buckets = tuple(ordered[i : i + batch])
            group = f"{tz}|{start}|{end}|{direction}|{buckets[0]}"
            chunks.extend(Chunk(tz, buckets, s, e, group, direction) for s, e in _blocks(start, end, direction, years_per_chunk))
    return chunks


def _incident_keys_sql() -> str:
    grid = grid_bucket_sql("a.latitude", "a.longitude")
    return f"SELECT DISTINCT {grid} AS grid_bucket, t.tz {INCIDENT_FROM_WHERE_SQL}"


async def load_coverage(conn: AsyncConnection) -> list[SeriesCoverage]:
    rows = (await conn.execute(text(
        f"WITH inc AS ({_incident_keys_sql()}) "
        "SELECT s.grid_bucket, s.tz, s.first_era5_date, s.last_era5_date, "
        "EXISTS (SELECT 1 FROM inc WHERE inc.grid_bucket = s.grid_bucket AND inc.tz = s.tz) AS incident "
        "FROM grid_bucket_series s ORDER BY s.grid_bucket, s.tz"
    ))).all()
    return [SeriesCoverage(int(b), str(tz), f, last, bool(inc)) for b, tz, f, last, inc in rows]


COVERAGE_UPDATE = text(
    "UPDATE grid_bucket_series SET first_era5_date = LEAST(COALESCE(first_era5_date, :s), :s), "
    "last_era5_date = GREATEST(COALESCE(last_era5_date, :e), :e) WHERE tz = :tz AND grid_bucket = ANY(:buckets)"
)


# Below this a forward chunk ending on the lag edge is a refresh of the newest days, so an
# all-unpublished answer means "nothing new yet"; a longer one coming back empty is a broken response.
PENDING_MAX_DAYS = 14


@dataclass(frozen=True)
class _Trim:
    ends: dict[int, date]
    problems: list[str]


def _last_observed(response: LocationResponse) -> date | None:
    """The last day with any value, read from the raw response before day_rows drops
    quarantined days."""
    d = response.daily
    last = None
    for i, day in enumerate(d.time):
        values = (d.temperature_2m_max[i], d.temperature_2m_min[i], d.precipitation_sum[i],
                  d.snowfall_sum[i], d.wind_speed_10m_max[i], d.wind_gusts_10m_max[i])
        if any(v is not None for v in values):
            last = day
    return last


def is_edge(chunk: Chunk, today: date) -> bool:
    """A forward chunk reaching into the last PENDING_MAX_DAYS before the lag edge. ERA5 can lag
    past ERA5_LAG_DAYS, and a forward gap splits at 31 December, so in January the chunk before
    the split can end in unpublished days too; it must get the edge rules, not a rejection."""
    return chunk.direction == "forward" and chunk.end > last_era5_day(today) - timedelta(days=PENDING_MAX_DAYS)


def _trim_lag_edge(
    chunk: Chunk, responses: Sequence[LocationResponse], core_kept: dict[int, date], *, today: date
) -> _Trim:
    """Open-Meteo returns NULL (or partly NULL) days for ERA5 days not yet final. An era5 row
    (rank 3) would replace a good stopgap row and the span would claim the day for good, so an
    edge chunk keeps each bucket's days only up to `core_kept`: its last day that survived
    validation with tmax, tmin and precipitation all present (M1). Trailing partial or
    quarantined edge days stay uncovered, keep their stopgap rows and are asked for again. A short
    edge chunk with no such day is pending: nothing published yet. A kept end more than
    PENDING_MAX_DAYS before the lag edge is not lag but a broken response, and rejects the chunk.
    Any other chunk is not trimmed, since trailing unobserved days there would leave a hole
    inside the span (a later chunk of the group extends past them), so they reject the chunk, as
    does a bucket with no observed day. There a quarantined day counts as observed (I2): it stays
    inside the span, missing for good, so it must not reject the chunk every run."""
    edge = is_edge(chunk, today)
    short = (chunk.end - chunk.start).days < PENDING_MAX_DAYS
    oldest_lag = last_era5_day(today) - timedelta(days=PENDING_MAX_DAYS)
    ends: dict[int, date] = {}
    problems: list[str] = []
    for b, response in zip(chunk.buckets, responses):
        last = core_kept.get(b) if edge else _last_observed(response)
        if last is None:
            if not (edge and short):
                problems.append(f"bucket {b}: no day in {chunk.start}..{chunk.end} has an observed value")
        elif edge and last < oldest_lag:
            problems.append(f"bucket {b}: edge chunk stops at {last}, more than {PENDING_MAX_DAYS} days "
                            f"before the lag edge")
        elif last < chunk.end and not edge:
            problems.append(f"bucket {b}: {chunk.direction} chunk ends in unobserved days after {last}")
        else:
            ends[b] = last
    return _Trim(ends, problems)


_SPAN_ENDS = text(
    "SELECT grid_bucket, last_era5_date FROM grid_bucket_series WHERE tz = :tz AND grid_bucket = ANY(:buckets) "
    "FOR UPDATE"
)


def _incomplete(responses: Sequence[LocationResponse], chunk: Chunk) -> bool:
    # The span is extended to chunk.end, so a day the response left out would never be bought.
    want = (chunk.end - chunk.start).days + 1
    return any(len(r.daily.time) != want for r in responses)


async def _write_chunk(
    engine: AsyncEngine,
    chunk: Chunk,
    run_id: uuid.UUID,
    responses: Sequence[LocationResponse],
    *,
    today: date,
    units: float,
    problem: str | None,
) -> tuple[RunStatus, Outcome]:
    """Outcome "pending": ok, but no bucket's span moved (nothing published yet). "trimmed": an
    ok edge chunk that left at least one bucket short of chunk.end, to be asked for again."""
    report = ValidationReport(SOURCE)
    rows: list[DayRow] = []
    ends: dict[int, date] = {}
    failed = problem is not None
    problems: list[str] = [problem] if problem else []
    if problem is None:
        for b, response in zip(chunk.buckets, responses):
            location = ValidationReport(SOURCE)
            rows.extend(day_rows(b, chunk.tz, response, today=today, origin="archive", model=ARCHIVE_MODEL,
                                 source="open_meteo_archive", report=location))
            if location.quarantined.get("timezone_mismatch"):
                failed = True
                problems.append(f"bucket {b}: response timezone differs from the series timezone")
            else:
                # M4: per location, so one broken series cannot hide inside a large batch. Chunk
                # sizes vary with the gap, so there is no row-count baseline to compare against.
                problems.extend(f"bucket {b}: {p}" for p in batch_gate(
                    location, previous_rows_in=None, count_tolerance=0.0, max_quarantine_share=MAX_QUARANTINE_SHARE))
            report.rows_in += location.rows_in
            report.accepted += location.accepted
            report.quarantined.update(location.quarantined)
            report.issues.extend(location.issues)
        if not failed:
            core_kept: dict[int, date] = {}
            for r in rows:
                if r.tmax is not None and r.tmin is not None and r.precip_mm is not None:
                    core_kept[r.grid_bucket] = max(r.date, core_kept.get(r.grid_bucket, date.min))
            trim = _trim_lag_edge(chunk, responses, core_kept, today=today)
            ends, problems = trim.ends, problems + trim.problems
    status: RunStatus = "failed" if failed else "rejected" if problems else "ok"
    outcome: Outcome = "full"
    async with engine.begin() as conn:
        await write_quarantine(conn, run_id, report)
        n = 0
        if status == "ok":
            if chunk.direction == "forward":
                # A forward chunk must continue its bucket's span: after an earlier chunk of the
                # group was trimmed, extending to this one would cover the trimmed days for good.
                # Such a bucket waits for the next run, which re-plans from its real last day.
                lasts: dict[int, date | None] = {
                    int(b): last for b, last in (await conn.execute(_SPAN_ENDS, {"tz": chunk.tz, "buckets": list(ends)})).all()
                }
                ends = {b: e for b, e in ends.items() if (last := lasts.get(b)) is None or last >= chunk.start - timedelta(days=1)}
            rows = [r for r in rows if r.grid_bucket in ends and r.date <= ends[r.grid_bucket]]
            if not ends:
                outcome = "pending"
            elif is_edge(chunk, today) and any(ends.get(b) != chunk.end for b in chunk.buckets):
                outcome = "trimmed"
            n = await upsert_rows(conn, rows, run_id=run_id)
            # Quarantined days (at most 1% per location) stay inside the span: they are missing for
            # good, never zero and never re-bought, which the quarantine rows record.
            by_end: dict[date, list[int]] = defaultdict(list)
            for b, e in ends.items():
                by_end[e].append(b)
            for e, buckets in sorted(by_end.items()):
                await conn.execute(COVERAGE_UPDATE, {"s": chunk.start, "e": e, "tz": chunk.tz, "buckets": buckets})
        await finish_run(conn, run_id, status=status, report=report, rows_upserted=n,
                         problems=problems or None, cost_units=units)
    return status, outcome


async def run(
    engine_factory: Callable[[], AsyncEngine],
    client: ArchiveClient,
    chunks: Sequence[Chunk],
    *,
    today: date,
    budget: Budget,
    window: ProWindow,
    clock: Clock | None = None,
    breaker: int | None = None,
) -> dict[str, object]:
    """Buy chunks in order until the budget would be exceeded, under the window lock with the
    window's spend re-read once the lock is held. Each chunk's writes, quarantine rows and final
    log status commit in one transaction; a failed or rejected chunk writes no conditions rows
    and blocks the rest of its group. `clock` stamps the spend (see pro_window.record_spend);
    None keeps the DB's own time. `breaker` stops the run after that many consecutive failed or
    rejected chunks, so an upstream outage cannot spend the window on doomed requests. A refused key
    stops the run after its first request whatever `breaker` says."""
    engine = engine_factory()
    done = failed = rejected = blocked = consecutive = pending_lag_edge = edge_trimmed = 0
    stopped = tripped = closed = key_refused = False
    failed_groups: set[str] = set()
    try:
        async with window_lock(engine):
            async with engine.connect() as conn:
                budget.spent = max(budget.spent, await units_spent(conn, window))
            for chunk in chunks:
                if chunk.group in failed_groups:
                    blocked += 1
                    continue
                # The lock's session can drop silently mid-run, releasing it to another job; re-reading
                # the logged spend before every chunk still holds both jobs to the one cap.
                async with engine.connect() as conn:
                    budget.spent = max(budget.spent, await units_spent(conn, window))
                units = chunk.units()
                if not budget.fits(units):
                    stopped = True
                    break
                at = clock() if clock else None
                if window_closed(window, at):
                    closed = True
                    break
                sha = sha256_rows([(chunk.tz,)] + [(b,) for b in chunk.buckets])
                # Deliberately not one transaction with finish_run (plan 1's contract): the run row and
                # its cost commit before the billed request, so a kill mid-chunk still counts (D5).
                async with engine.begin() as conn:
                    run_id = await start_run(conn, source=SOURCE, window_start=chunk.start, window_end=chunk.end,
                                             content_sha256=sha)
                    await record_spend(conn, run_id, units, at=at)
                budget.spend(units)
                locations = [Location(b, *bucket_center(b), chunk.tz) for b in chunk.buckets]
                fetched = await paid_fetch(engine, client, locations, chunk.start, chunk.end, run_id=run_id,
                                           units=units, budget=budget, at=at)
                responses, billed, problem = fetched.responses, fetched.billed, fetched.problem
                stopped = stopped or fetched.budget_exhausted
                if problem is None and _incomplete(responses, chunk):
                    problem = f"response does not cover every day of {chunk.start}..{chunk.end}"
                status, outcome = await _write_chunk(engine, chunk, run_id, responses, today=today, units=billed,
                                                     problem=problem)
                if status == "ok" and outcome == "pending":
                    # Nothing published yet is neither progress nor failure: the breaker's count
                    # is left exactly as it was, and the group stays open for the next run.
                    pending_lag_edge += 1
                elif status == "ok":
                    done += 1
                    if outcome == "trimmed":
                        edge_trimmed += 1
                    consecutive = 0
                else:
                    failed_groups.add(chunk.group)
                    consecutive += 1
                    if status == "failed":
                        failed += 1
                    else:
                        rejected += 1
                if fetched.key_refused:
                    key_refused = True
                    break
                if breaker is not None and consecutive >= breaker:
                    tripped = True
                    break
                if stopped:
                    break
    finally:
        await engine.dispose()
    return {"chunks": len(chunks), "done": done, "pending_lag_edge": pending_lag_edge, "edge_trimmed": edge_trimmed,
            "failed": failed,
            "rejected": rejected,
            "blocked_after_failure": blocked, "stopped_for_budget": stopped, "stopped_after_failures": tripped,
            "stopped_window_closed": closed, "stopped_key_refused": key_refused}


class PruneRefused(Exception):
    def __init__(self, message: str, kept: int) -> None:
        super().__init__(message)
        self.kept = kept


async def prune(conn: AsyncConnection, *, today: date, history_years: int = HISTORY_YEARS) -> tuple[int, int]:
    """Delete stopgap and forecast rows older than the 3-year window; return (incident series kept, rows deleted).

    ERA5 rows are not deleted here: move_old_years_to_archive moves a non-incident series' old complete years
    into the weather archive and deletes them only once verified there (owner ruling 2026-12-22).

    The incident guard stays: an empty set or one that shrank sharply since the last successful prune (a broken
    view, a lost tz backfill) points at broken inputs the window should not buy against, so refuse instead, before
    any row is touched. Runs on the caller's transaction; the caller logs the outcome with log_prune in that
    same transaction."""
    cutoff = history_start(today, history_years)
    inc = _incident_keys_sql()
    kept = int((await conn.execute(text(f"SELECT count(*) FROM ({inc}) k"))).scalar_one())
    previous = await last_ok_rows_in(conn, PRUNE_SOURCE)
    if kept == 0:
        raise PruneRefused("no incident series found; refusing to prune", kept)
    if previous and kept < (1 - MAX_INCIDENT_DROP) * previous:
        raise PruneRefused(f"incident series dropped from {previous} to {kept}; refusing to prune", kept)
    # ingest has no DELETE on cell_daily_conditions (0021): the function deletes only stopgap and forecast rows.
    deleted = (await conn.execute(text("SELECT internal.prune_stale_conditions(:cutoff)"), {"cutoff": cutoff})).scalar_one()
    return kept, int(deleted)


ARCHIVE_PRUNE_SOURCE = "era5_archive_prune"


@dataclass(frozen=True)
class OldYear:
    grid_bucket: int
    tz: str
    year: int
    complete: bool


async def old_years(conn: AsyncConnection, *, today: date, history_years: int = HISTORY_YEARS) -> list[OldYear]:
    """Each non-incident series' ERA5 years before the 3-year window, and whether the series holds the year whole.
    Incident series are never moved: accident_conditions and the conditions model read them in place."""
    inc = _incident_keys_sql()
    rows = (await conn.execute(text(
        f"WITH inc AS ({inc}) SELECT c.grid_bucket, c.tz, extract(year FROM c.date)::int AS y, count(*) "
        "FROM cell_daily_conditions c WHERE c.record_kind = 'era5' AND c.date < :cutoff "
        "AND NOT EXISTS (SELECT 1 FROM inc WHERE inc.grid_bucket = c.grid_bucket AND inc.tz = c.tz) "
        "GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
    ), {"cutoff": history_start(today, history_years)})).all()
    return [OldYear(int(b), str(tz), int(y), int(n) == (date(int(y) + 1, 1, 1) - date(int(y), 1, 1)).days)
            for b, tz, y, n in rows]


_SPAN_AFTER_MOVE = text(
    "UPDATE grid_bucket_series SET "
    "first_era5_date = CASE WHEN last_era5_date >= :start THEN :start END, "
    "last_era5_date = CASE WHEN last_era5_date >= :start THEN last_era5_date END "
    "WHERE grid_bucket = :b AND tz = :tz AND first_era5_date < :start"
)


def coverage_after_move(coverage: Sequence[SeriesCoverage], years: Sequence[OldYear]) -> list[SeriesCoverage]:
    """The spans move_old_years_to_archive leaves, assuming every complete old year verifies: a series that moved
    years starts on 1 January after the last one, or has no span when nothing is left after it (the fill then buys
    its 3 years again). Planning and dry runs read coverage before the prune runs, so they apply this."""
    last_moved: dict[tuple[int, str], int] = {}
    for y in years:
        if y.complete:
            key = (y.grid_bucket, y.tz)
            last_moved[key] = max(last_moved.get(key, y.year), y.year)
    out: list[SeriesCoverage] = []
    for s in coverage:
        moved = last_moved.get((s.grid_bucket, s.tz))
        if moved is not None and s.first is not None and s.last is not None and s.first < date(moved + 1, 1, 1):
            start = date(moved + 1, 1, 1)
            s = SeriesCoverage(s.grid_bucket, s.tz, start if s.last >= start else None,
                               s.last if s.last >= start else None, s.incident)
        out.append(s)
    return out


async def move_old_years_to_archive(
    engine: AsyncEngine, *, today: date, history_years: int = HISTORY_YEARS,
) -> dict[str, object]:
    """Owner ruling 2026-12-22: a non-incident series' complete ERA5 years older than the 3-year window move into
    internal.weather_archive, then leave cell_daily_conditions. One transaction per series-year: copy the year
    into the archive, then internal.prune_archived_year deletes it only if the archive row holds every day with
    identical values, and raises (rolling the copy back too) otherwise. A partial year is never deleted (it
    cannot be archived whole). A series whose span lost its head starts at the first kept year; one with nothing
    left in the window is reset, as the old prune did, and the fill buys its 3 years again."""
    async with engine.connect() as conn:
        years = await old_years(conn, today=today, history_years=history_years)
    report = ValidationReport(ARCHIVE_PRUNE_SOURCE)
    deleted = refused = partial = 0
    async with engine.begin() as conn:
        run_id = await start_run(conn, source=ARCHIVE_PRUNE_SOURCE, window_start=None, window_end=None,
                                 content_sha256=None)
    try:
        for y in years:
            report.rows_in += 1
            if not y.complete:
                partial += 1
                continue
            try:
                async with engine.begin() as conn:
                    await weather_archive.derive_from_conditions(conn, [(y.grid_bucket, y.tz)], y.year, y.year, run_id)
                    n = (await conn.execute(text("SELECT internal.prune_archived_year(:b, :tz, :y)"),
                                            {"b": y.grid_bucket, "tz": y.tz, "y": y.year})).scalar_one()
                    # In the delete's transaction, so a span never claims days that are gone.
                    await conn.execute(_SPAN_AFTER_MOVE, {"b": y.grid_bucket, "tz": y.tz,
                                                          "start": date(y.year + 1, 1, 1)})
            except DBAPIError as exc:
                if "prune_archived_year" not in str(exc.orig):
                    raise
                refused += 1
                report.quarantine(f"{y.grid_bucket}:{y.tz}:{y.year}", "archive_not_verified")
                continue
            report.accept()
            deleted += int(n)
        async with engine.begin() as conn:
            await write_quarantine(conn, run_id, report)
            await finish_run(conn, run_id, status="rejected" if refused else "ok", report=report, rows_upserted=deleted,
                             problems=[f"{refused} series-years not verified in the archive; kept"] if refused else None)
    except Exception as exc:
        # The run row must not stay 'running': rows already moved are committed, and the log says how far it got.
        async with engine.begin() as conn:
            await write_quarantine(conn, run_id, report)
            await finish_run(conn, run_id, status="failed", report=report, rows_upserted=deleted,
                             problems=[f"unexpected error: {type(exc).__name__}"])
        raise
    return {"years_moved": report.accepted, "rows_deleted": deleted, "years_refused": refused,
            "partial_years_kept": partial}


async def log_prune(conn: AsyncConnection, *, status: RunStatus, kept: int, deleted: int, problem: str | None) -> None:
    report = ValidationReport(PRUNE_SOURCE)
    report.rows_in = kept
    run_id = await start_run(conn, source=PRUNE_SOURCE, window_start=None, window_end=None, content_sha256=None)
    await finish_run(conn, run_id, status=status, report=report, rows_upserted=deleted,
                     problems=[problem] if problem else None)
