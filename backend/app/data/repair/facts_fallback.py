"""r11-fallback: R11 rows loaded before PR #77 re-decided with the loader's fallback-point rule.

The loader now stores a trusted label on a point R3 marked as a fallback as region_fallback
(`accident_facts.plan_new`). Rows it inserted earlier kept the CSV's label, and neither R3 (it
skips rows it did not label) nor the loader (new rows only) re-decides them, so this step does.
Dry run by default; `--apply` writes through the repair framework, audited per field."""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.data.repair.framework import Change, pending, run_step
from app.data.repair.geocode import TRUSTED_POINT_PRECISIONS
from app.pipelines.accident_facts import METHOD, fallback_points
from app.pipelines.validate import ValidationReport

RULE_VERSION = "r11-fallback-v1"
RELABEL = "region_fallback"
CHANGE_METHOD = "r3_fallback_point"

ROWS_SQL = text(
    "SELECT accident_id, latitude, longitude, geocode_precision, tz, mp_route_id FROM accidents "
    "WHERE geocode_method = :m AND latitude IS NOT NULL AND longitude IS NOT NULL ORDER BY accident_id"
)
LABEL_HISTORY_SQL = text(
    "SELECT DISTINCT accident_id, rule_version FROM internal.accident_revisions WHERE field = 'geocode_precision'"
)


@dataclass(frozen=True)
class FactsPoint:
    accident_id: int
    lat: float
    lon: float
    precision: str | None
    tz: str | None
    mp_route_id: int | None


def relabel_changes(
    rows: Iterable[FactsPoint], fallback: set[tuple[float, float]], label_history: Mapping[int, set[str]]
) -> tuple[list[Change], Counter[str]]:
    """Same test as the loader: a trusted label at a fallback point (3-decimal rounding)."""
    changes: list[Change] = []
    skipped: Counter[str] = Counter()
    for r in rows:
        if r.precision not in TRUSTED_POINT_PRECISIONS or (round(r.lat, 3), round(r.lon, 3)) not in fallback:
            continue
        if label_history.get(r.accident_id, set()) - {RULE_VERSION}:
            # An audited rule (an owner review included) set this label after the load: not ours to replace.
            skipped["labelled_elsewhere"] += 1
            continue
        changes.append(Change(r.accident_id, "geocode_precision", RELABEL, CHANGE_METHOD))
    return changes, skipped


async def _rows(conn: AsyncConnection) -> list[FactsPoint]:
    result = await conn.execute(ROWS_SQL, {"m": METHOD})
    return [
        FactsPoint(int(r.accident_id), float(r.latitude), float(r.longitude), r.geocode_precision, r.tz,
                   None if r.mp_route_id is None else int(r.mp_route_id))
        for r in result
    ]


async def _label_history(conn: AsyncConnection) -> dict[int, set[str]]:
    history: dict[int, set[str]] = {}
    for accident_id, version in (await conn.execute(LABEL_HISTORY_SQL)).all():
        history.setdefault(int(accident_id), set()).add(str(version))
    return history


def _ids(rows: Sequence[FactsPoint], changes: Sequence[Change], attr: str) -> list[int]:
    targets = {c.accident_id for c in changes}
    return sorted(r.accident_id for r in rows if r.accident_id in targets and getattr(r, attr) is not None)


async def run_r11_fallback(conn: AsyncConnection, args: argparse.Namespace) -> dict[str, object]:
    rows = await _rows(conn)
    changes, skipped = relabel_changes(rows, await fallback_points(conn), await _label_history(conn))
    report = ValidationReport("repair:r11-fallback")
    for c in changes:
        report.quarantine(str(c.accident_id), RELABEL)
    summary = await run_step(
        conn, step="r11-fallback", rule_version=RULE_VERSION, changes=changes, report=report, apply=args.apply
    )
    if not args.apply:
        would = await pending(conn, changes, rule_version=RULE_VERSION)
        summary |= {"would_change": len(would), "would_change_ids": sorted({c.accident_id for c in would})}
    # The loader's rule also stores no zone and matches no route there. The step changes only the label:
    # a held zone is cleared by the next `localday register` (no longer point_trusted), a held link stays
    # until the owner rules. Both are listed so a runbook can stop on them.
    return summary | {
        "skipped": dict(sorted(skipped.items())),
        "tz_held_ids": _ids(rows, changes, "tz"),
        "route_held_ids": _ids(rows, changes, "mp_route_id"),
    }
