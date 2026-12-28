"""R2l (r2-lookup-v1) and R2m (r2-midmonth-v1): AAC accident days from the reviewed date lookups,
then the mid-month stand-in for what the lookups could not date (owner rulings 2026-12-22).

R2l reads a reviewed lookup CSV (one row per AAC record: the day a public source gives, and
whether that source is `exact` about this accident or only `likely`). A found day replaces a
month, year or unknown row's date only when it agrees with what is stored: the same month and
year for a month row; for a year row, a year inside R1's [year_lo, year_hi] when R1 left a range,
else the stored year; for an unknown row (R1 could not date it), a year inside R1's range, and
then R1's own year_unverified exclusion is lifted. Anything else, and every row whose note
carries `year_check` or `shared_event` (the source may describe another accident, or one
accident filed as several records), goes to the owner via r2l-export and is never written.
`likely` days are written like `exact` ones and tagged, so the model can weight or drop them.
The lookup's URL is not stored in the database (news URLs carry names); the CSV, kept private,
is the provenance and the method names the source type. Rerunnable as lookups arrive: an
applied row reads as already done.

R2m runs only after an R2l apply: an AAC month row still without its day keeps its stored 15th
and is tagged `assumed_mid_month` ("auto-set to the 15th so its in the middle ... ONLY DO THAT
AFTER" the lookups). Its date_precision stays 'month'. A month row stored on another day is moved
to the 15th of its month first (owner 2026-12-22, records 5047 and 5070). A row the lookup CSV
still lists as `unsearched` is held untagged until the remaining lookups run (owner 2026-12-22).
A later R2l run that finds the day replaces the tag.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.data.repair import review
from app.data.repair.dates import R2L_VERSION, R2M_VERSION, YEAR_UNVERIFIED, raw_rows
from app.data.repair.framework import Change, fetch_accidents, run_step
from app.data.repair.sources import source_family
from app.pipelines.validate import ValidationReport

IN_SCOPE_PRECISIONS = frozenset({"month", "year", "unknown"})
FOUND_CONFIDENCES = frozenset({"exact", "likely"})
LOOKUP_CONFIDENCES = FOUND_CONFIDENCES | {"none", "unsearched"}
REVIEW_FLAGS = ("year_check", "shared_event")
NOTE_FLAGS = (*REVIEW_FLAGS, "candidate_in_note")
MID_MONTH = "assumed_mid_month"
MID_MONTH_DAY = 15
LOOKUP_YEAR_SOURCE = "date_lookup"
DATE_FIELDS = ("date", "year", "date_precision", "year_lo", "year_hi", "year_source")
REQUIRED_COLUMNS = ("source_id", "internal_id", "stored_date", "precision", "found_day", "confidence",
                    "source_type", "source_url", "note")
_FLAG = re.compile(r"\b(" + "|".join(NOTE_FLAGS) + r")\b")
# The method column is free text in the audit; only a controlled token from the CSV reaches it.
_SOURCE_TYPE = re.compile(r"^[a-z][a-z_]{0,39}$", re.ASCII)

Kind = Literal["apply", "review", "skip"]


@dataclass(frozen=True)
class LookupRow:
    line: int
    accident_id: int | None
    source_id: str
    stored_date: date | None
    found_day: date | None
    confidence: str
    source_type: str
    source_url: str
    note: str
    flags: frozenset[str]


@dataclass(frozen=True)
class LiveRow:
    accident_id: int
    source_id: str | None
    aac: bool
    stored: date | None
    year: int | None
    year_lo: int | None
    year_hi: int | None
    precision: str | None
    raw_date: date | None


@dataclass(frozen=True)
class Verdict:
    kind: Kind
    reason: str


def _parse_date(value: str, *, line: int, column: str) -> date | None:
    value = value.strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"lookup row {line}: {column} {value!r} is not YYYY-MM-DD") from exc


def read_lookups(path: Path) -> list[LookupRow]:
    out: list[LookupRow] = []
    seen: set[int] = set()
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in REQUIRED_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"{path.name}: missing columns {missing}")
        for line, row in enumerate(reader, start=2):
            confidence = (row["confidence"] or "").strip().lower()
            if confidence not in LOOKUP_CONFIDENCES:
                raise ValueError(f"lookup row {line}: confidence {confidence!r} not in {sorted(LOOKUP_CONFIDENCES)}")
            found = _parse_date(row["found_day"] or "", line=line, column="found_day")
            if (found is not None) != (confidence in FOUND_CONFIDENCES):
                raise ValueError(f"lookup row {line}: a found_day needs confidence exact/likely, and only then")
            source_type = (row["source_type"] or "").strip().lower()
            if source_type and not _SOURCE_TYPE.match(source_type):
                raise ValueError(f"lookup row {line}: source_type {source_type!r} is not a plain token")
            raw_id = (row["internal_id"] or "").strip()
            if raw_id and not raw_id.isdecimal():
                raise ValueError(f"lookup row {line}: invalid internal_id {raw_id!r}")
            accident_id = int(raw_id) if raw_id else None
            if accident_id is not None:
                if accident_id in seen:
                    raise ValueError(f"lookup row {line}: duplicate internal_id {accident_id}")
                seen.add(accident_id)
            note = (row["note"] or "").strip()
            out.append(
                LookupRow(
                    line=line,
                    accident_id=accident_id,
                    source_id=(row["source_id"] or "").strip(),
                    stored_date=_parse_date(row["stored_date"] or "", line=line, column="stored_date"),
                    found_day=found,
                    confidence=confidence,
                    source_type=source_type,
                    source_url=(row["source_url"] or "").strip(),
                    note=note,
                    flags=frozenset(_FLAG.findall(note)),
                )
            )
    return out


def _in_range(year: int, lo: int | None, hi: int | None) -> bool:
    return lo is not None and hi is not None and lo <= year <= hi


def judge(row: LookupRow, live: LiveRow | None, *, decided_elsewhere: bool = False) -> Verdict:
    """What R2l does with one lookup row. Pure, so a read-only dry run can replay it."""
    for flag in REVIEW_FLAGS:
        if flag in row.flags:
            return Verdict("review", flag)
    if row.found_day is None:
        return Verdict("review", "candidate_in_note") if "candidate_in_note" in row.flags else Verdict("skip", "no_day")
    found = row.found_day
    # Without the date the lookup was made against, a moved date cannot be detected.
    if row.stored_date is None:
        return Verdict("review", "no_stored_date")
    if live is None:
        return Verdict("review", "not_found")
    if not live.aac:
        return Verdict("review", "not_aac")
    if (live.source_id or "").strip().lower() != row.source_id.lower():
        return Verdict("review", "source_id_mismatch")
    if live.precision == "day":
        return Verdict("skip", "already_day") if live.stored == found else Verdict("review", "day_differs")
    if live.precision not in IN_SCOPE_PRECISIONS:
        return Verdict("review", "precision_unset")
    if decided_elsewhere:
        return Verdict("review", "decided_elsewhere")
    # The lookup was made against one stored date: the live one, or the snapshot's before R1 moved it.
    if row.stored_date not in (live.stored, live.raw_date):
        return Verdict("review", "stored_date_changed")
    if live.precision == "month":
        if live.stored is None or (live.stored.year, live.stored.month) != (found.year, found.month):
            return Verdict("review", "month_contradiction")
    elif live.precision == "year":
        if live.year_lo is not None and live.year_hi is not None:
            if not _in_range(found.year, live.year_lo, live.year_hi):
                return Verdict("review", "outside_r1_range")
        else:
            stored_year = live.stored.year if live.stored is not None else live.year
            if stored_year != found.year:
                return Verdict("review", "year_contradiction")
    else:
        if live.year_lo is None or live.year_hi is None:
            return Verdict("review", "unknown_without_range")
        if not _in_range(found.year, live.year_lo, live.year_hi):
            return Verdict("review", "outside_r1_range")
    return Verdict("apply", row.confidence)


def changes_for(row: LookupRow, live: LiveRow, *, excluded_reason: str | None, may_lift: bool) -> list[Change]:
    assert row.found_day is not None
    found, a = row.found_day, live.accident_id
    method = f"r2l-lookup:{row.source_type or 'unspecified'}"
    # date_confidence first: on a row R2m tagged, moving the date or precision while the tag still
    # says assumed_mid_month would break 0019's mid-month check.
    changes = [
        Change(a, "date_confidence", row.confidence, method),
        Change(a, "date", found, method),
        Change(a, "date_precision", "day", method),
    ]
    if live.year != found.year:
        changes.append(Change(a, "year", found.year, method))
    # A day row carries one year, never R1's range (incidents read lo != hi as ranged).
    if live.year_lo is not None or live.year_hi is not None:
        changes += [Change(a, f, found.year, method) for f, v in (("year_lo", live.year_lo), ("year_hi", live.year_hi))
                    if v != found.year]
    if any(c.field in ("year", "year_lo", "year_hi") for c in changes):
        changes.append(Change(a, "year_source", LOOKUP_YEAR_SOURCE, method))
    # Only R1/R2's own "we do not know the year" exclusion is lifted; any other reason stands.
    if excluded_reason == YEAR_UNVERIFIED and may_lift:
        changes.append(Change(a, "excluded_reason", None, method))
    return changes


async def decided_elsewhere(conn: AsyncConnection, fields: Sequence[str] = DATE_FIELDS) -> set[int]:
    """Rows where an owner decision or a rule outside R1/R2 (r1-*, r2-*) wrote one of `fields`."""
    result = await conn.execute(
        text(
            "SELECT DISTINCT accident_id FROM internal.accident_revisions "
            "WHERE field = ANY(CAST(:fields AS text[])) AND rule_version NOT LIKE 'r1-%' AND rule_version NOT LIKE 'r2-%'"
        ),
        {"fields": list(fields)},
    )
    return {int(a) for a in result.scalars()}


def _int(value: object) -> int | None:
    return None if value is None else int(float(str(value)))


def _date(value: object) -> date | None:
    return value if isinstance(value, date) else None


def _str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def live_row(r: Mapping[str, object], raw_date: date | None) -> LiveRow:
    return LiveRow(
        accident_id=int(str(r["accident_id"])),
        source_id=_str(r["source_id"]),
        aac=source_family(_str(r["source"])) == "aac",
        stored=_date(r["date"]),
        year=_int(r["year"]),
        year_lo=_int(r["year_lo"]),
        year_hi=_int(r["year_hi"]),
        precision=_str(r["date_precision"]),
        raw_date=raw_date,
    )


@dataclass(frozen=True)
class Pass:
    lookups: list[LookupRow]
    verdicts: list[tuple[LookupRow, Verdict]]
    live: dict[int, LiveRow]
    excluded: dict[int, str | None]
    exclusion_owned: set[int]
    sha256: str


def _lookup_path(args: argparse.Namespace, step: str) -> Path:
    if not args.review_file:
        raise SystemExit(f"{step} needs --review-file <reviewed lookup CSV>")
    return Path(args.review_file)


async def _pass(conn: AsyncConnection, path: Path) -> Pass:
    lookups = read_lookups(path)
    rows = await fetch_accidents(
        conn, ["source", "source_id", "date", "year", "year_lo", "year_hi", "date_precision", "excluded_reason"]
    )
    raw = {int(str(r["accident_id"])): _date(r["date"]) for r in await raw_rows(conn)}
    live = {int(str(r["accident_id"])): live_row(r, raw.get(int(str(r["accident_id"])))) for r in rows}
    excluded = {int(str(r["accident_id"])): _str(r["excluded_reason"]) for r in rows}
    blocked = await decided_elsewhere(conn)
    verdicts = [
        (lk, judge(lk, None if lk.accident_id is None else live.get(lk.accident_id),
                   decided_elsewhere=lk.accident_id in blocked))
        for lk in lookups
    ]
    return Pass(lookups, verdicts, live, excluded, await decided_elsewhere(conn, ("excluded_reason",)),
                hashlib.sha256(path.read_bytes()).hexdigest())


def _tally(p: Pass) -> dict[str, object]:
    by_kind: dict[str, Counter[str]] = {}
    for _, v in p.verdicts:
        by_kind.setdefault(v.kind, Counter())[v.reason] += 1
    return {
        "lookup_rows": len(p.lookups),
        "lookup_sha256": p.sha256,
        "verdicts": {k: dict(sorted(c.items())) for k, c in sorted(by_kind.items())},
    }


async def run_r2l(conn: AsyncConnection, args: argparse.Namespace) -> dict[str, object]:
    p = await _pass(conn, _lookup_path(args, "r2l"))
    report = ValidationReport("repair:r2l")
    changes: list[Change] = []
    applied_by: Counter[str] = Counter()
    lifted = 0
    for lk, v in p.verdicts:
        if v.kind == "review":
            report.quarantine(str(lk.accident_id or lk.source_id), v.reason)
            continue
        if v.kind == "skip":
            continue
        assert lk.accident_id is not None
        live = p.live[lk.accident_id]
        row_changes = changes_for(lk, live, excluded_reason=p.excluded[lk.accident_id],
                                  may_lift=lk.accident_id not in p.exclusion_owned)
        lifted += any(c.field == "excluded_reason" for c in row_changes)
        applied_by[f"{live.precision}:{lk.confidence}"] += 1
        changes += row_changes
        report.accept()
    result = await run_step(conn, step="r2l", rule_version=R2L_VERSION, changes=changes, report=report,
                            apply=args.apply)
    return {
        "r2l": result,
        **_tally(p),
        "dated_by_precision_confidence": dict(sorted(applied_by.items())),
        "dated": {c: sum(n for k, n in applied_by.items() if k.endswith(f":{c}")) for c in sorted(FOUND_CONFIDENCES)},
        "exclusion_lifted": lifted,
        "owner_review": sum(1 for _, v in p.verdicts if v.kind == "review"),
    }


EXPORT_COLUMNS = ("accident_id", "source_id", "live_date", "date_precision", "year_lo", "year_hi", "found_day",
                  "confidence", "source_type", "source_url", "reason", "note")


def export_rows(p: Pass) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for lk, v in p.verdicts:
        if v.kind != "review":
            continue
        live = None if lk.accident_id is None else p.live.get(lk.accident_id)
        out.append({
            "accident_id": lk.accident_id, "source_id": lk.source_id,
            "live_date": None if live is None else live.stored,
            "date_precision": None if live is None else live.precision,
            "year_lo": None if live is None else live.year_lo, "year_hi": None if live is None else live.year_hi,
            "found_day": lk.found_day, "confidence": lk.confidence, "source_type": lk.source_type,
            "source_url": lk.source_url, "reason": v.reason, "note": lk.note,
        })
    return out


async def run_r2l_export(conn: AsyncConnection, args: argparse.Namespace) -> dict[str, object]:
    if args.apply:
        raise SystemExit("r2l-export is read-only: drop --apply")
    if not args.out:
        raise SystemExit("r2l-export needs --out (a path under data/review/)")
    p = await _pass(conn, _lookup_path(args, "r2l-export"))
    rows = export_rows(p)
    review._write(Path(args.out), rows, EXPORT_COLUMNS, "owner_note", overwrite=args.overwrite)
    return {"exported": len(rows), "path": str(Path(args.out).resolve()), **_tally(p),
            "instructions": "correct the row in the lookup CSV (found_day, confidence; clear the flag once "
                            "checked) and rerun r2l; nothing is imported from this file"}


async def require_r2l(conn: AsyncConnection) -> None:
    applied = await conn.execute(
        text(
            "SELECT 1 FROM source_ingest_log WHERE source = 'repair:r2l' AND status = 'ok' "
            "AND validation_report->>'rule_version' = :v LIMIT 1"
        ),
        {"v": R2L_VERSION},
    )
    if applied.first() is None:
        raise SystemExit(f"r2m runs only after the lookups: apply r2l ({R2L_VERSION}) first")


def held_by_lookups(lookups: Sequence[LookupRow]) -> tuple[set[int], set[str]]:
    """Accident ids and source ids the lookups have not searched yet (owner 2026-12-22: hold their
    mid-month tag until the remaining lookups run). Source ids cover rows the CSV lists without an
    internal id."""
    pending = [lk for lk in lookups if lk.confidence == "unsearched"]
    return ({lk.accident_id for lk in pending if lk.accident_id is not None},
            {lk.source_id.lower() for lk in pending if lk.source_id})


def mid_month_changes(
    rows: Sequence[Mapping[str, object]],
    blocked: set[int],
    report: ValidationReport,
    held: tuple[set[int], set[str]] = (set(), set()),
) -> tuple[list[Change], int]:
    changes: list[Change] = []
    already = 0
    held_ids, held_sources = held
    for r in rows:
        if r["date_precision"] != "month" or source_family(_str(r["source"])) != "aac":
            continue
        a, d = int(str(r["accident_id"])), _date(r["date"])
        if r["date_confidence"] is not None:
            already += 1
            continue
        if d is None:
            report.quarantine(str(a), "no_date")
            continue
        if a in blocked:
            report.quarantine(str(a), "decided_elsewhere")
            continue
        row_changes: list[Change] = []
        if d.day != MID_MONTH_DAY:
            # Owner 2026-12-22 (records 5047, 5070, stored on the 1st): a month-only AAC row sits on
            # the 15th. The date moves before the tag, which 0019 allows only on the 15th.
            row_changes.append(Change(a, "date", d.replace(day=MID_MONTH_DAY), "r2m-to-15th"))
        if a in held_ids or (_str(r["source_id"]) or "").strip().lower() in held_sources:
            report.quarantine(str(a), "held_unsearched")
        else:
            row_changes.append(Change(a, "date_confidence", MID_MONTH, "r2m-mid-month"))
            report.accept()
        changes += row_changes
    return changes, already


async def run_r2m(conn: AsyncConnection, args: argparse.Namespace) -> dict[str, object]:
    await require_r2l(conn)
    held = held_by_lookups(read_lookups(_lookup_path(args, "r2m")))
    rows = await fetch_accidents(conn, ["source", "source_id", "date", "date_precision", "date_confidence"])
    report = ValidationReport("repair:r2m")
    changes, already = mid_month_changes(rows, await decided_elsewhere(conn), report, held)
    result = await run_step(conn, step="r2m", rule_version=R2M_VERSION, changes=changes, report=report,
                            apply=args.apply)
    return {"r2m": result, "tagged": sum(c.field == "date_confidence" for c in changes),
            "moved_to_15th": sum(c.field == "date" for c in changes), "already_tagged": already,
            **{k: report.quarantined[k] for k in ("held_unsearched", "decided_elsewhere", "no_date")}}
