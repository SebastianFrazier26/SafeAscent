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
from dataclasses import asdict, dataclass
from collections.abc import Iterable, Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.config import settings
from app.ml.conditions_model import (FAMILY_OF, ReferentScheme, FACTORS, Adopted, Case, ConditionsConfig, ConditionsEstimate,
                                     DayValues, Family, Stratum, build_strata, calendar_doy, data_hash, definitions,
                                     estimate, referent_days)

# One linked route per accident (the lowest route id when a legacy link lists several), so a case has one
# type group and one elevation. Unlinked accidents have no type group and are not cases (spec §1.1).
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
    "min_exposed_cases, definitions, validation, cm_cap_rock_family, cm_cap_mountain) VALUES (:version, 'candidate', "
    ":hash, :n, :n_likely, :w, :alpha, :min_exposed, CAST(:defs AS jsonb), CAST(:val AS jsonb), :cap_rock, :cap_mtn)")
INSERT_FACTOR_SQL = text(
    "INSERT INTO model.condition_factors (version, factor, family, beta, se, rr, ci_lo, ci_hi, p_value, p_holm, "
    "beta_exact_only, n_strata, n_exposed_cases, adopted, multiplier, reason) VALUES (:version, :factor, :family, "
    ":beta, :se, :rr, :ci_lo, :ci_hi, :p_value, :p_holm, :beta_exact_only, :n_strata, :n_exposed_cases, :adopted, "
    ":multiplier, :reason)")
ACTIVE_FACTORS_SQL = text(
    "SELECT m.version, f.factor, f.family, f.multiplier, f.ci_lo, f.ci_hi, m.cm_cap_rock_family, m.cm_cap_mountain "
    "FROM model.condition_models m "
    "LEFT JOIN model.condition_factors f ON f.version = m.version AND f.adopted WHERE m.status = 'active'")
RETIRE_SQL = text("UPDATE model.condition_models SET status = 'retired' WHERE status = 'active'")
ACTIVATE_SQL = text("UPDATE model.condition_models SET status = 'active', activated_at = now() "
                    "WHERE version = :version AND status = 'candidate'")


def config_from_settings() -> ConditionsConfig:
    return ConditionsConfig(likely_weight=settings.CM_LIKELY_WEIGHT, referent_scheme=settings.CM_REFERENT_SCHEME,
                            cross_year_years=settings.CM_CROSS_YEAR_YEARS,
                            min_exposed_cases=settings.CM_MIN_EXPOSED_CASES, holdout_share=settings.CM_HOLDOUT_SHARE)


class ActivationRefused(Exception):
    pass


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
                      last: date | None, config: ConditionsConfig) -> dict[tuple[int, str, date], DayValues]:
    wanted: set[tuple[int, str, date]] = set()
    for c in cases:
        b, t = cell_of[c.case_id]
        days = {c.day, *referent_days(c.day, "same_month", last=last),
                *referent_days(c.day, "cross_year", years=config.cross_year_years, last=last)}
        for d in days:
            wanted.update({(b, t, d), (b, t, d - timedelta(days=1))})
    keys = sorted(wanted)
    days_v: dict[tuple[int, str, date], tuple[float | None, ...]] = {}
    for start in range(0, len(keys), 50_000):
        chunk = keys[start:start + 50_000]
        rows = (await conn.execute(DAYS_SQL, {"b": [k[0] for k in chunk], "t": [k[1] for k in chunk],
                                              "d": [k[2] for k in chunk]})).all()
        for b, t, d, *vals in rows:
            days_v[(int(b), str(t), d)] = tuple(None if v is None else float(v) for v in vals)
    clim: dict[tuple[int, int], tuple[float | None, ...]] = {}
    buckets = sorted({b for b, _ in cell_of.values()})
    for b, dy, *vals in (await conn.execute(CLIM_SQL, {"b": buckets})).all():
        clim[(int(b), int(dy))] = tuple(None if v is None else float(v) for v in vals)
    out: dict[tuple[int, str, date], DayValues] = {}
    for (b, t, d) in keys:
        today, prev, cl = days_v.get((b, t, d)), days_v.get((b, t, d - timedelta(days=1))), clim.get((b, calendar_doy(d)))
        if today is None or cl is None:
            continue
        out[(b, t, d)] = DayValues(tmax=today[0], tmin=today[1], precip=today[2], snow=today[3], gust=today[4],
                                   precip_prev=None if prev is None else prev[2],
                                   snow_prev=None if prev is None else prev[3],
                                   tmax_p90=cl[0], tmin_p10=cl[1], precip_p90=cl[2], gust_p90=cl[3])
    return out


@dataclass
class Dataset:
    primary: dict[Family, list[Stratum]]
    sensitivity: dict[str, dict[Family, list[Stratum]]]
    n_cases: int
    n_likely: int


async def build_dataset(conn: AsyncConnection, likely_ids: frozenset[int], config: ConditionsConfig) -> Dataset:
    cases, cell_of = await read_cases(conn, likely_ids)
    last = (await conn.execute(LAST_ERA5_SQL)).scalar_one_or_none()
    values = await read_values(conn, cases, cell_of, last, config)

    def get(c: Case, d: date) -> DayValues | None:
        return values.get((*cell_of[c.case_id], d))

    primary = build_strata(cases, get, config=config, last=last)
    other: ReferentScheme = "cross_year" if config.referent_scheme == "same_month" else "same_month"
    sens = {f"referents_{other}": build_strata(cases, get, config=config, scheme=other, last=last)}
    return Dataset(primary, sens, len(cases), sum(1 for c in cases if c.likely))


async def write_estimate(conn: AsyncConnection, version: str, est: ConditionsEstimate, *, hash_: str, n: int,
                         n_likely: int, config: ConditionsConfig) -> None:
    defs = {**definitions(), "config": asdict(config),
            "sensitivity": {f"{f.factor}:{f.family}": f.sensitivity for f in est.factors if f.sensitivity}}
    await conn.execute(INSERT_MODEL_SQL, {
        "version": version, "hash": hash_, "n": n, "n_likely": n_likely, "w": config.likely_weight,
        "alpha": config.alpha, "min_exposed": config.min_exposed_cases, "defs": json.dumps(defs),
        "val": json.dumps(est.validation, default=str), "cap_rock": est.caps["rock_family"],
        "cap_mtn": est.caps["mountain"]})
    for f in est.factors:
        lo, hi = f.ci
        await conn.execute(INSERT_FACTOR_SQL, {
            "version": version, "factor": f.factor, "family": f.family, "beta": f.beta, "se": f.se, "rr": f.rr,
            "ci_lo": lo, "ci_hi": hi, "p_value": f.p_value, "p_holm": f.p_holm, "beta_exact_only": f.beta_exact_only,
            "n_strata": f.n_strata, "n_exposed_cases": f.n_exposed_cases, "adopted": f.adopted,
            "multiplier": f.multiplier, "reason": f.reason})


async def load_active(conn: AsyncConnection) -> tuple[str | None, dict[tuple[str, Family], Adopted], dict[Family, float]]:
    """(active version or None, its adopted factors, its per-family data caps). An active version that adopted
    nothing gives {} and caps of 1: CM = 1."""
    version: str | None = None
    adopted: dict[tuple[str, Family], Adopted] = {}
    caps: dict[Family, float] = {"rock_family": 1.0, "mountain": 1.0}
    for v, factor, family, mult, lo, hi, cap_rock, cap_mtn in (await conn.execute(ACTIVE_FACTORS_SQL)).all():
        version = str(v)
        caps = {"rock_family": float(cap_rock), "mountain": float(cap_mtn)}
        if factor is not None:
            fam: Family = "mountain" if family == "mountain" else "rock_family"
            adopted[(str(factor), fam)] = Adopted(float(mult), float(lo), float(hi))
    return version, adopted, caps


async def activate(conn: AsyncConnection, version: str) -> None:
    """Retire the active version and activate `version`, in the caller's transaction. Raises (so the caller's
    transaction rolls back and the live model stays) unless `version` is a candidate."""
    await conn.execute(RETIRE_SQL)
    if (await conn.execute(ACTIVATE_SQL, {"version": version})).rowcount != 1:
        raise ActivationRefused(f"no candidate conditions model {version!r}")


CAL_SQL = text(
    "SELECT c.grid_bucket, c.tz, c.date, c.record_kind, c.tmax, c.tmin, c.precip_mm, c.snowfall_cm, c.gust_max_ms, "
    "p.precip_mm, p.snowfall_cm FROM cell_daily_conditions c "
    "LEFT JOIN cell_daily_conditions p ON p.grid_bucket = c.grid_bucket AND p.tz = c.tz AND p.date = c.date - 1 "
    "WHERE (c.record_kind IN ('forecast', 'stopgap') AND c.date >= :since) OR (c.record_kind = 'era5' AND "
    "(c.grid_bucket, CAST(extract(month FROM c.date) AS int)) IN (SELECT grid_bucket, CAST(extract(month FROM date) "
    "AS int) FROM cell_daily_conditions WHERE record_kind IN ('forecast', 'stopgap') AND date >= :since))")


def factor_frequencies(days: Iterable[DayValues]) -> dict[str, tuple[int, int]]:
    """(days the factor holds, days it could be evaluated) per factor, each at its first group and at the cell's
    own elevation. Sandstone needs a route, so it is not counted."""
    out: dict[str, tuple[int, int]] = {}
    for v in days:
        for f in FACTORS:
            if f.name == "wet_sandstone":
                continue
            x = f.indicator(v, 0.0, False)
            if x is None:
                continue
            hit, n = out.get(f.name, (0, 0))
            out[f.name] = (hit + int(x), n + 1)
    return out


def _f(x: object) -> float | None:
    return None if x is None else float(str(x))


async def calibration(conn: AsyncConnection, since: date) -> dict[str, dict[str, float | int | None]]:
    """Spec §1.2 training/serving check: each factor's frequency on Forecast-API days (forecast and stopgap
    rows since `since`) against its frequency on ERA5 days of the same cells and calendar months. A large gap
    means the forecast and the archive disagree about how often a factor happens, so the fitted multiplier
    would be applied at the wrong rate."""
    rows = (await conn.execute(CAL_SQL, {"since": since})).all()
    clim: dict[tuple[int, int], tuple[float | None, ...]] = {}
    for b, dy, *vals in (await conn.execute(CLIM_SQL, {"b": sorted({int(r[0]) for r in rows})})).all():
        clim[(int(b), int(dy))] = tuple(None if v is None else float(v) for v in vals)
    groups: dict[str, list[DayValues]] = {"forecast": [], "era5": []}
    for b, _t, d, kind, tmax, tmin, pr, sn, gust, ppr, psn in rows:
        cl = clim.get((int(b), calendar_doy(d)))
        if cl is None:
            continue
        groups["era5" if kind == "era5" else "forecast"].append(DayValues(
            tmax=_f(tmax), tmin=_f(tmin), precip=_f(pr), snow=_f(sn), gust=_f(gust), precip_prev=_f(ppr),
            snow_prev=_f(psn), tmax_p90=cl[0], tmin_p10=cl[1], precip_p90=cl[2], gust_p90=cl[3]))
    fc, er = factor_frequencies(groups["forecast"]), factor_frequencies(groups["era5"])
    out: dict[str, dict[str, float | int | None]] = {}
    for name in sorted(set(fc) | set(er)):
        (fh, fn), (eh, en) = fc.get(name, (0, 0)), er.get(name, (0, 0))
        out[name] = {"forecast_share": fh / fn if fn else None, "n_forecast": fn,
                     "era5_share": eh / en if en else None, "n_era5": en}
    return out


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
    cal = sub.add_parser("calibration")
    cal.add_argument("--since", type=date.fromisoformat, required=True)
    args = ap.parse_args(argv)
    from app.ml.db import trainer_engine

    engine = trainer_engine()
    try:
        if args.cmd == "calibration":
            async with engine.connect() as conn:
                print(json.dumps(await calibration(conn, args.since), indent=2))
            return 0
        if args.cmd == "activate":
            try:
                async with engine.begin() as conn:
                    await activate(conn, args.version)
            except ActivationRefused as exc:
                print(f"refused: {exc}")
                return 1
            print(f"activated {args.version}")
            return 0
        likely = frozenset(int(x) for x in args.likely_ids.read_text().split()) if args.likely_ids else frozenset()
        config = config_from_settings()
        async with engine.begin() as conn:
            ds = await build_dataset(conn, likely, config)
            if not any(ds.primary.values()):
                print("no usable strata: ERA5 history or climatology missing (needs C3)")
                return 1
            est = estimate(ds.primary, config=config, sensitivity=ds.sensitivity)
            h = data_hash(ds.primary)
            version = f"cm-{date.today().isoformat()}-{h[:8]}"
            print(json.dumps({"version": version, **_summary(est)}, default=str, indent=2))
            if not args.dry_run:
                await write_estimate(conn, version, est, hash_=h, n=ds.n_cases, n_likely=ds.n_likely, config=config)
        return 0
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(sys.argv[1:])))
