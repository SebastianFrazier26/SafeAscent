"""Reads the case-crossover dataset from our own database, fits app.ml.conditions_model, and stores the
versioned factors (spec 2026-12-22 rev 2 §1). Runs as trainer from the owner's Mac, like app.ml.train:

    uv run --group train python -m app.ml.conditions_store fit [--likely-ids FILE] [--dry-run]
    uv run --group train python -m app.ml.conditions_store activate --version V

`fit` writes a `candidate` version (or prints it with --dry-run); only `activate` makes the nightly job use
it. Needs C3's ERA5 rows and the cell climatology: before those exist every case drops out and the fit
says so instead of producing numbers."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import defaultdict
from collections.abc import Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.ml.conditions_model import (ALPHA, FAMILY_OF, LIKELY_WEIGHT, MIN_EXPOSED_CASES, Adopted, Case,
                                     ConditionsEstimate, DayValues, Family, build_strata, control_days, data_hash,
                                     definitions, estimate)

# One linked route per accident (the lowest route id when a legacy link lists several), so a case has one
# type group and one elevation. Unlinked accidents have no type group and are not cases (spec §1.3).
CASES_SQL = text(
    "SELECT DISTINCT ON (ac.accident_id) ac.accident_id, ac.grid_bucket, ac.tz, ac.date, r.type_group, "
    "f.elevation_m, n.ref_elevation_m, f.lithology "
    "FROM accident_conditions ac "
    "JOIN accident_route_links l ON l.accident_id = ac.accident_id "
    "JOIN canonical_routes r ON r.route_id = l.route_id AND r.type_group <> 'unknown' "
    "LEFT JOIN route_static_features f ON f.route_id = r.route_id "
    "LEFT JOIN cell_climate_normals n ON n.grid_bucket = ac.grid_bucket "
    "AND n.month = CAST(extract(month FROM ac.date) AS smallint) "
    "WHERE ac.day_offset = 0 ORDER BY ac.accident_id, l.route_id")
DAYS_SQL = text(
    "SELECT c.grid_bucket, c.tz, c.date, c.tmax, c.tmin, c.precip_mm, c.snowfall_cm, c.gust_max_ms "
    "FROM cell_daily_conditions c "
    "JOIN unnest(CAST(:b AS integer[]), CAST(:t AS text[]), CAST(:d AS date[])) AS k(b, t, d) "
    "ON k.b = c.grid_bucket AND k.t = c.tz AND k.d = c.date WHERE c.record_kind = 'era5'")
CLIM_SQL = text(
    "SELECT grid_bucket, doy, tmax_p90, tmin_p10, precip_p90, gust_p90 FROM cell_climatology "
    "WHERE grid_bucket = ANY(CAST(:b AS integer[]))")
LAST_ERA5_SQL = text("SELECT max(date) FROM cell_daily_conditions WHERE record_kind = 'era5'")
INSERT_MODEL_SQL = text(
    "INSERT INTO model.condition_models (version, status, data_hash, n_cases, n_cases_likely, likely_weight, alpha, "
    "min_exposed_cases, definitions, validation) VALUES (:version, 'candidate', :hash, :n, :n_likely, :w, :alpha, "
    ":min_exposed, CAST(:defs AS jsonb), CAST(:val AS jsonb))")
INSERT_FACTOR_SQL = text(
    "INSERT INTO model.condition_factors (version, factor, family, beta, se, rr, ci_lo, ci_hi, p_value, p_holm, "
    "beta_exact_only, n_strata, n_exposed_cases, adopted, multiplier, reason) VALUES (:version, :factor, :family, "
    ":beta, :se, :rr, :ci_lo, :ci_hi, :p_value, :p_holm, :beta_exact_only, :n_strata, :n_exposed_cases, :adopted, "
    ":multiplier, :reason)")
ACTIVE_FACTORS_SQL = text(
    "SELECT m.version, f.factor, f.family, f.multiplier, f.ci_lo, f.ci_hi FROM model.condition_models m "
    "LEFT JOIN model.condition_factors f ON f.version = m.version AND f.adopted WHERE m.status = 'active'")
RETIRE_SQL = text("UPDATE model.condition_models SET status = 'retired' WHERE status = 'active'")
ACTIVATE_SQL = text("UPDATE model.condition_models SET status = 'active', activated_at = now() "
                    "WHERE version = :version AND status = 'candidate'")


def doy(d: date) -> int:
    return d.timetuple().tm_yday


async def read_cases(conn: AsyncConnection, likely_ids: frozenset[int]) -> tuple[list[Case], dict[int, tuple[int, str]]]:
    cases, cell_of = [], {}
    for aid, bucket, tz, day, group, route_elev, cell_elev, lith in (await conn.execute(CASES_SQL)).all():
        if bucket is None or tz is None or group not in FAMILY_OF:
            continue
        # The lapse correction needs both elevations; with either unknown the cell's own temperature is used.
        delta = float(route_elev) - float(cell_elev) if route_elev is not None and cell_elev is not None else 0.0
        cases.append(Case(int(aid), FAMILY_OF[str(group)], str(group), day, int(aid) in likely_ids, delta,
                          lith is not None and "sandstone" in str(lith).lower()))
        cell_of[int(aid)] = (int(bucket), str(tz))
    return cases, cell_of


async def read_values(conn: AsyncConnection, cases: Sequence[Case], cell_of: dict[int, tuple[int, str]],
                      last: date | None) -> dict[tuple[int, str, date], DayValues]:
    wanted: set[tuple[int, str, date]] = set()
    for c in cases:
        b, t = cell_of[c.case_id]
        for d in [c.day, *control_days(c.day, last=last)]:
            wanted.update({(b, t, d), (b, t, d - timedelta(days=1))})
    keys = sorted(wanted)
    days: dict[tuple[int, str, date], tuple[float | None, ...]] = {}
    for start in range(0, len(keys), 50_000):
        chunk = keys[start:start + 50_000]
        rows = (await conn.execute(DAYS_SQL, {"b": [k[0] for k in chunk], "t": [k[1] for k in chunk],
                                              "d": [k[2] for k in chunk]})).all()
        for b, t, d, *vals in rows:
            days[(int(b), str(t), d)] = tuple(None if v is None else float(v) for v in vals)
    clim: dict[tuple[int, int], tuple[float | None, ...]] = {}
    buckets = sorted({b for b, _ in cell_of.values()})
    for b, dy, *vals in (await conn.execute(CLIM_SQL, {"b": buckets})).all():
        clim[(int(b), int(dy))] = tuple(None if v is None else float(v) for v in vals)
    out: dict[tuple[int, str, date], DayValues] = {}
    for (b, t, d) in keys:
        today, prev, cl = days.get((b, t, d)), days.get((b, t, d - timedelta(days=1))), clim.get((b, doy(d)))
        if today is None or cl is None:
            continue
        out[(b, t, d)] = DayValues(tmax=today[0], tmin=today[1], precip=today[2], snow=today[3], gust=today[4],
                                   precip_prev=None if prev is None else prev[2],
                                   snow_prev=None if prev is None else prev[3],
                                   tmax_p90=cl[0], tmin_p10=cl[1], precip_p90=cl[2], gust_p90=cl[3])
    return out


async def build_dataset(conn: AsyncConnection, likely_ids: frozenset[int],
                        likely_weight: float = LIKELY_WEIGHT) -> tuple[dict[Family, list[Any]], int, int]:
    cases, cell_of = await read_cases(conn, likely_ids)
    last = (await conn.execute(LAST_ERA5_SQL)).scalar_one_or_none()
    values = await read_values(conn, cases, cell_of, last)
    case_days: defaultdict[tuple[int, str], set[date]] = defaultdict(set)
    for c in cases:
        case_days[cell_of[c.case_id]].add(c.day)

    def get(c: Case, d: date) -> DayValues | None:
        return values.get((*cell_of[c.case_id], d))

    def busy(c: Case, d: date) -> bool:
        return d in case_days[cell_of[c.case_id]]

    strata = build_strata(cases, get, likely_weight=likely_weight, busy=busy, last=last)
    return dict(strata), len(cases), sum(1 for c in cases if c.likely)


async def write_estimate(conn: AsyncConnection, version: str, est: ConditionsEstimate, *, hash_: str, n: int,
                         n_likely: int, likely_weight: float) -> None:
    await conn.execute(INSERT_MODEL_SQL, {
        "version": version, "hash": hash_, "n": n, "n_likely": n_likely, "w": likely_weight, "alpha": ALPHA,
        "min_exposed": MIN_EXPOSED_CASES, "defs": json.dumps(definitions()), "val": json.dumps(est.validation)})
    for f in est.factors:
        lo, hi = f.ci
        await conn.execute(INSERT_FACTOR_SQL, {
            "version": version, "factor": f.factor, "family": f.family, "beta": f.beta, "se": f.se, "rr": f.rr,
            "ci_lo": lo, "ci_hi": hi, "p_value": f.p_value, "p_holm": f.p_holm, "beta_exact_only": f.beta_exact_only,
            "n_strata": f.n_strata, "n_exposed_cases": f.n_exposed_cases, "adopted": f.adopted,
            "multiplier": f.multiplier, "reason": f.reason})


async def load_active(conn: AsyncConnection) -> tuple[str | None, dict[tuple[str, Family], Adopted]]:
    """(active version or None, its adopted factors). An active version that adopted nothing gives {}: CM = 1."""
    version: str | None = None
    adopted: dict[tuple[str, Family], Adopted] = {}
    for v, factor, family, mult, lo, hi in (await conn.execute(ACTIVE_FACTORS_SQL)).all():
        version = str(v)
        if factor is not None:
            fam: Family = "mountain" if family == "mountain" else "rock_family"
            adopted[(str(factor), fam)] = Adopted(float(mult), float(lo), float(hi))
    return version, adopted


async def activate(conn: AsyncConnection, version: str) -> bool:
    await conn.execute(RETIRE_SQL)
    return bool((await conn.execute(ACTIVATE_SQL, {"version": version})).rowcount == 1)


def _summary(est: ConditionsEstimate) -> dict[str, Any]:
    return {"factors": [{"factor": f.factor, "family": f.family, "rr": f.rr, "ci": f.ci, "p_holm": f.p_holm,
                         "exposed_cases": f.n_exposed_cases, "adopted": f.adopted, "reason": f.reason}
                        for f in est.factors], "validation": est.validation}


async def _main(argv: Sequence[str]) -> int:
    ap = argparse.ArgumentParser(prog="app.ml.conditions_store")
    sub = ap.add_subparsers(dest="cmd", required=True)
    fit = sub.add_parser("fit")
    fit.add_argument("--likely-ids", type=Path, help="file of accident ids whose date is 'likely', one per line")
    fit.add_argument("--dry-run", action="store_true")
    act = sub.add_parser("activate")
    act.add_argument("--version", required=True)
    args = ap.parse_args(argv)
    from app.ml.db import trainer_engine

    engine = trainer_engine()
    try:
        if args.cmd == "activate":
            async with engine.begin() as conn:
                ok = await activate(conn, args.version)
            print(f"activated {args.version}" if ok else f"refused: no candidate {args.version}")
            return 0 if ok else 1
        likely = frozenset(int(x) for x in args.likely_ids.read_text().split()) if args.likely_ids else frozenset()
        async with engine.begin() as conn:
            strata, n, n_likely = await build_dataset(conn, likely)
            if not any(strata.values()):
                print("no usable strata: ERA5 history or climatology missing (needs C3)")
                return 1
            est = estimate(strata)
            h = data_hash(strata)
            version = f"cm-{date.today().isoformat()}-{h[:8]}"
            print(json.dumps({"version": version, **_summary(est)}, default=str, indent=2))
            if not args.dry_run:
                await write_estimate(conn, version, est, hash_=h, n=n, n_likely=n_likely, likely_weight=LIKELY_WEIGHT)
        return 0
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(sys.argv[1:])))
