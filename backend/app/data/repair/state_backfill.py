"""Reviewed state backfill for held accidents with no state (owner ruling 2026-12-21).

Owner: "have an agent research where those mountains are and we can backfill state info and use
that as our policy here". An agent fills a proposal CSV (place text -> US state or foreign
province, confidence, reason, source); the owner reviews it; this module reads it back and shows,
as a DRY RUN, how the D3 held-link proposals change once those states are filled in. It never
writes the database: the CLI runs as the read-only `analyst` role in a READ ONLY transaction that
is rolled back. Writing `accidents.state` is a later, owner-present step (not built).

Run from backend/ with the runbook helpers sourced and TARGET_HOST set to a Neon branch host:
    ( _need_target && _load ./.env.analyst && \
      ANALYST_DATABASE_URL="$(_retarget "$ANALYST_DATABASE_URL")" \
      uv run python -m app.data.repair.state_backfill --review-file ../data/review/<file>.csv )
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine
from sqlalchemy.pool import NullPool

from app.data.repair import held_links, review
from app.data.repair.geocode import classify_state
from app.data.repair.held_links import HIGH, LINK, HeldRow, Proposal

BACKFILL_VERSION = "d3-state-v1"
SURE, LIKELY, UNKNOWN = "sure", "likely", "unknown"
AGREE, DIFFERENT, LEAVE_BLANK = "agree", "different", "leave_blank"
COLUMNS = ["accident_id", "place_text", "route_text", "proposed_state", "country", "confidence", "reason",
           "source", "owner_decision", "owner_state"]
_REQUIRED = frozenset({"accident_id", "proposed_state", "country", "confidence", "owner_decision", "owner_state"})


@dataclass(frozen=True)
class Backfill:
    accident_id: int
    place_text: str
    proposed_state: str | None
    confidence: str
    decision: str | None
    owner_state: str | None


def _region(value: str, where: str) -> str:
    """A state value R3 can classify: a US state (us:XX) or a foreign province/country (foreign:XX).
    Anything else would land as 'unmapped' and stop `r3 --apply` at the r3-states check."""
    kind = classify_state(value)
    if not (kind.startswith("us:") or kind.startswith("foreign:")):
        raise ValueError(f"{where}: {value!r} is not a US state or a known foreign province/country")
    return kind


def read_backfill(path: Path) -> list[Backfill]:
    out: list[Backfill] = []
    seen: set[int] = set()
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        missing = _REQUIRED - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{path.name}: missing columns {sorted(missing)}")
        for number, row in enumerate(reader, start=1):
            where = f"{path.name} row {number}"
            raw_id = (row.get("accident_id") or "").strip()
            if not raw_id.isdecimal():
                raise ValueError(f"{where}: invalid accident_id {raw_id!r}")
            aid = int(raw_id)
            if aid in seen:
                raise ValueError(f"{where}: duplicate accident_id {aid}")
            seen.add(aid)
            conf = (row.get("confidence") or "").strip().lower()
            if conf not in (SURE, LIKELY, UNKNOWN):
                raise ValueError(f"{where}: confidence {conf!r} not in sure/likely/unknown")
            state = (row.get("proposed_state") or "").strip() or None
            country = (row.get("country") or "").strip()
            if conf == UNKNOWN and state is not None:
                raise ValueError(f"{where}: an 'unknown' row proposes no state")
            if conf != UNKNOWN:
                if state is None:
                    raise ValueError(f"{where}: a '{conf}' row needs a proposed_state")
                # A foreign place must stay foreign: never forced into a US state, and vice versa.
                if _region(state, where).startswith("us:") != (country.upper() == "US"):
                    raise ValueError(f"{where}: proposed_state {state!r} does not agree with country {country!r}")
            decision = (row.get("owner_decision") or "").strip().lower() or None
            if decision not in (None, AGREE, DIFFERENT, LEAVE_BLANK):
                raise ValueError(f"{where}: owner_decision {decision!r} not in agree/different/leave_blank")
            owner_state = (row.get("owner_state") or "").strip() or None
            if decision == DIFFERENT:
                if owner_state is None:
                    raise ValueError(f"{where}: 'different' needs owner_state")
                _region(owner_state, where)
            elif owner_state is not None:
                raise ValueError(f"{where}: owner_state is only read with 'different'")
            if decision == AGREE and state is None:
                raise ValueError(f"{where}: 'agree' on a row that proposes no state")
            out.append(Backfill(aid, (row.get("place_text") or "").strip(), state, conf, decision, owner_state))
    return out


def resolve(rows: Sequence[Backfill], *, accept_unreviewed_sure: bool) -> dict[int, str]:
    """accident_id -> the state to use. An owner decision always wins; an undecided row counts only
    when it is 'sure' and the owner accepted the unreviewed sure rows wholesale."""
    out: dict[int, str] = {}
    for r in rows:
        if r.decision == AGREE and r.proposed_state:
            out[r.accident_id] = r.proposed_state
        elif r.decision == DIFFERENT and r.owner_state:
            out[r.accident_id] = r.owner_state
        elif r.decision is None and accept_unreviewed_sure and r.confidence == SURE and r.proposed_state:
            out[r.accident_id] = r.proposed_state
    return out


def fill_states(held: Sequence[HeldRow], states: Mapping[int, str]) -> list[HeldRow]:
    """The held rows with backfilled states; a row that already has a state is never overwritten."""
    by_id = {h.accident_id: h for h in held}
    for aid in states:
        if aid in by_id and (by_id[aid].state or "").strip():
            raise ValueError(f"accident {aid} already has a state; the backfill only fills blanks")
    return [replace(h, state=states[h.accident_id]) if h.accident_id in states else h for h in held]


def outcome(p: Proposal) -> str:
    if p.confidence != HIGH:
        return "unsure"
    return "confident_link" if p.action == LINK else "confident_leave_unlinked"


def leave_reason(p: Proposal) -> str:
    if p.action == LINK:
        return ""
    if "outside the US" in p.reason:
        return "outside_us"
    if "another state" in p.reason:
        return "wrong_state"
    if "No state in the record" in p.reason:
        return "no_state"
    return "other"


def compare(before: Sequence[Proposal], after: Sequence[Proposal], ids: frozenset[int]) -> dict[str, object]:
    b = {p.accident_id: p for p in before if p.accident_id in ids}
    a = {p.accident_id: p for p in after if p.accident_id in ids}
    return {
        "rows": len(a),
        "before": dict(sorted(Counter(outcome(p) for p in b.values()).items())),
        "after": dict(sorted(Counter(outcome(p) for p in a.values()).items())),
        "after_leave_reason": dict(sorted(Counter(leave_reason(p) for p in a.values() if p.action != LINK).items())),
        "changed": sum(1 for i in a if (a[i].action, a[i].route_id, a[i].confidence)
                       != (b[i].action, b[i].route_id, b[i].confidence)),
        "backfill_version": BACKFILL_VERSION,
    }


DRY_RUN_COLUMNS = ["accident_id", "state_used", "before", "after", "after_route_id", "after_reason", "backfill_version"]


def dry_run_rows(before: Sequence[Proposal], after: Sequence[Proposal], states: Mapping[int, str]) -> list[dict[str, object]]:
    b = {p.accident_id: p for p in before}
    return [{"accident_id": p.accident_id, "state_used": states[p.accident_id], "before": outcome(b[p.accident_id]),
             "after": outcome(p), "after_route_id": p.route_id, "after_reason": p.reason,
             "backfill_version": BACKFILL_VERSION} for p in after if p.accident_id in states]


def dry_run(held: Sequence[HeldRow], catalog: Mapping[int, held_links.CatalogRoute], states: Mapping[int, str]
            ) -> tuple[list[Proposal], list[Proposal], dict[str, object]]:
    blank = frozenset(h.accident_id for h in held if not (h.state or "").strip())
    before = held_links.propose_all(held, catalog)
    after = held_links.propose_all(fill_states(held, states), catalog)
    filled = blank & frozenset(states)
    result = compare(before, after, filled) | {
        "held_blank_state": len(blank), "filled": len(filled), "left_blank": len(blank - filled),
        "backfill_ids_not_held_blank": len(frozenset(states) - blank),
    }
    return before, after, result


async def run(conn: AsyncConnection, review_file: Path, accept_unreviewed_sure: bool,
              out: Path | None, overwrite: bool) -> dict[str, object]:
    states = resolve(read_backfill(review_file), accept_unreviewed_sure=accept_unreviewed_sure)
    held = await held_links.load_held(conn)
    catalog = await held_links.load_catalog(conn)
    before, after, result = dry_run(held, catalog, states)
    if out is not None:
        review._write(out, dry_run_rows(before, after, states), DRY_RUN_COLUMNS, "owner_note", overwrite=overwrite)
        result |= {"out": str(out)}
    return result


async def _main(args: argparse.Namespace) -> None:
    from app.pipelines.db import verified_connect_args

    url = held_links._engine_url()
    engine = create_async_engine(url, poolclass=NullPool,
                                 connect_args=verified_connect_args(url, var="ANALYST_DATABASE_URL"))
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SET TRANSACTION READ ONLY"))
            try:
                result = await run(conn, Path(args.review_file), bool(args.accept_unreviewed_sure),
                                   Path(args.out) if args.out else None, bool(args.overwrite))
            finally:
                await conn.rollback()
    finally:
        await engine.dispose()
    print(json.dumps(result, sort_keys=True))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.data.repair.state_backfill",
                                     description="Dry run only: nothing is written to the database.")
    parser.add_argument("--review-file", required=True, help="the reviewed state backfill CSV")
    parser.add_argument("--accept-unreviewed-sure", action="store_true",
                        help="count 'sure' rows with no owner_decision as accepted")
    parser.add_argument("--out", help="per-row dry-run CSV under data/review/ (gitignored)")
    parser.add_argument("--overwrite", action="store_true", help="replace an existing --out file")
    return parser


if __name__ == "__main__":
    asyncio.run(_main(build_parser().parse_args()))
