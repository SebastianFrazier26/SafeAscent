"""Stage D3 apply steps (owner-present; dry run by default), as `ingest` through `python -m app.data.repair`.

`d3-states` writes the reviewed state backfill into `accidents.state` (rule d3-state-v1), only where the
row has no state. Canadian places are written too: the owner's "record canadian accidents but leave out
for now" (2026-12-21) records them; linking leaves them out.

`d3-links` applies the reviewed D3 link proposals (held_links_v2 CSVs) without re-deciding anything:
- held rows: a `link` the pass rated high (owner, links page v2: "accept confident links"), or a row
  whose `owner_decision` says `link`/`no_link`, becomes an `accident_legacy_links` row, method `owner`,
  r10_version d3-held-v2 (a confident `leave_unlinked` keeps its area). R10 never links a held row, so
  these rows are D3's alone; everything else stays held.
- kept rows: the owner's kept-links answers (`held_links_v2.OWNER_KEPT_ANSWERS`). A pick on an MP route
  replaces `accidents.mp_route_id` (audited, d3-kept-v1); a pick on a supplemental route clears it
  (its foreign key is to `mp_routes`) and links the route through `accident_legacy_links`, which the
  `accident_route_links` view reads whenever `mp_route_id` is NULL.
"""

from __future__ import annotations

import argparse
import csv
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.catalog_ids import SUPPLEMENTAL_ID_FLOOR
from app.data.repair import held_links_v2 as v2
from app.data.repair import state_backfill
from app.data.repair.framework import Change, run_step
from app.data.repair.held_links import HIGH, LEAVE, LINK, load_held
from app.pipelines.validate import ValidationReport

STATE_VERSION = state_backfill.BACKFILL_VERSION
KEPT_VERSION = "d3-kept-v1"
HELD_LINK_VERSION = v2.HELD_VERSION


def _read(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    versions = {r.get("held_version") for r in rows}
    if versions - {HELD_LINK_VERSION}:
        raise ValueError(f"{path.name}: held_version {sorted(str(v) for v in versions)} is not {HELD_LINK_VERSION}")
    return rows


def _int(value: str | None) -> int | None:
    value = (value or "").strip()
    return int(value) if value else None


async def run_d3_states(conn: AsyncConnection, args: argparse.Namespace) -> dict[str, object]:
    if not args.review_file:
        raise SystemExit("d3-states needs --review-file (the reviewed state backfill CSV)")
    states = state_backfill.resolve(state_backfill.read_backfill(Path(args.review_file)),
                                    accept_unreviewed_sure=bool(args.accept_unreviewed_sure))
    current = {int(a): s for a, s in (await conn.execute(text(
        "SELECT accident_id, state FROM accidents WHERE accident_id = ANY(CAST(:ids AS integer[]))"),
        {"ids": sorted(states)})).all()}
    missing = sorted(set(states) - set(current))
    if missing:
        raise ValueError(f"accidents {missing[:10]} (of {len(missing)}) are not in this database")
    report = ValidationReport(f"repair:{STATE_VERSION}")
    changes: list[Change] = []
    already = 0
    for aid, value in sorted(states.items()):
        have = (current[aid] or "").strip()
        if have == value:
            already += 1
            report.accept()
        elif have:
            # The backfill only fills blanks: a state that arrived since review is never overwritten.
            report.quarantine(str(aid), "has_other_state")
        else:
            changes.append(Change(aid, "state", value, "owner_backfill"))
            report.accept()
    if report.quarantined_total() and args.apply:
        raise ValueError(f"{report.quarantined_total()} rows already carry another state; refusing to apply")
    result = await run_step(conn, step="d3-states", rule_version=STATE_VERSION, changes=changes, report=report,
                            apply=bool(args.apply))
    regions = Counter("us" if state_backfill._region(v, "state").startswith("us:") else "foreign"
                      for v in states.values())
    return result | {"states": len(states), "already_set": already, "by_region": dict(sorted(regions.items()))}


FIX_VERSION = "d3-state-fix-v1"
FIX_COLUMNS = ["accident_id", "old_state", "new_state", "place_text", "evidence", "decided_by"]


@dataclass(frozen=True)
class StateFix:
    accident_id: int
    old_state: str
    new_state: str


def read_state_fixes(path: Path) -> list[StateFix]:
    """The owner-ruled corrections (2026-12-22: "correct wrong recorded states where the place is
    known"). Each row names the state it replaces, so a state that moved since review is refused."""
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        missing = set(FIX_COLUMNS) - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{path.name}: missing columns {sorted(missing)}")
        out: list[StateFix] = []
        seen: set[int] = set()
        for number, row in enumerate(reader, start=1):
            where = f"{path.name} row {number}"
            raw = (row["accident_id"] or "").strip()
            if not raw.isdecimal():
                raise ValueError(f"{where}: invalid accident_id {raw!r}")
            aid = int(raw)
            if aid in seen:
                raise ValueError(f"{where}: duplicate accident_id {aid}")
            seen.add(aid)
            old, new = (row["old_state"] or "").strip(), (row["new_state"] or "").strip()
            if not old:
                raise ValueError(f"{where}: old_state is blank (blank states are d3-states' job)")
            state_backfill._region(new, where)
            if old == new:
                raise ValueError(f"{where}: new_state equals old_state")
            if not (row["evidence"] or "").strip() or not (row["decided_by"] or "").strip():
                raise ValueError(f"{where}: evidence and decided_by are required")
            out.append(StateFix(aid, old, new))
    return out


async def run_d3_state_fix(conn: AsyncConnection, args: argparse.Namespace) -> dict[str, object]:
    if not args.review_file:
        raise SystemExit("d3-state-fix needs --review-file (the state corrections CSV)")
    fixes = read_state_fixes(Path(args.review_file))
    current = {int(a): s for a, s in (await conn.execute(text(
        "SELECT accident_id, state FROM accidents WHERE accident_id = ANY(CAST(:ids AS integer[]))"),
        {"ids": sorted(f.accident_id for f in fixes)})).all()}
    missing = sorted({f.accident_id for f in fixes} - set(current))
    if missing:
        raise ValueError(f"accidents {missing[:10]} (of {len(missing)}) are not in this database")
    report = ValidationReport(f"repair:{FIX_VERSION}")
    changes: list[Change] = []
    already = 0
    for f in fixes:
        have = (current[f.accident_id] or "").strip()
        if have == f.new_state:
            already += 1
            report.accept()
        elif have != f.old_state:
            report.quarantine(str(f.accident_id), "state_changed_since_review")
        else:
            report.accept()
            changes.append(Change(f.accident_id, "state", f.new_state, "agent_correction"))
    if args.apply and report.quarantined_total():
        raise ValueError(f"{report.quarantined_total()} rows no longer carry the reviewed old_state; refusing to apply")
    result = await run_step(conn, step="d3-state-fix", rule_version=FIX_VERSION, changes=changes, report=report,
                            apply=bool(args.apply))
    return result | {"fixes": len(fixes), "already_set": already}


@dataclass(frozen=True)
class HeldLink:
    accident_id: int
    route_id: int | None
    area_id: int | None


@dataclass(frozen=True)
class KeptChange:
    accident_id: int
    old_route_id: int
    route_id: int


def held_decisions(rows: Sequence[Mapping[str, str]]) -> tuple[list[HeldLink], list[int], Counter[str]]:
    """(links to write, accidents the owner said no_link to, counts by outcome)."""
    links: list[HeldLink] = []
    no_link: list[int] = []
    counts: Counter[str] = Counter()
    for n, r in enumerate(rows, start=2):
        aid = int(r["accident_id"])
        decision = (r.get("owner_decision") or "").strip().lower()
        if decision not in ("", "link", "no_link", "skip"):
            raise ValueError(f"line {n}: owner_decision {decision!r} not in link/no_link/skip")
        confident = r["confidence"] == HIGH
        if decision == "skip":
            counts["owner_skip"] += 1
        elif decision == "no_link":
            no_link.append(aid)
            counts["owner_no_link"] += 1
        elif r["proposal"] == LINK and (confident or decision == "link"):
            rid = _int(r.get("route_id"))
            if rid is None:
                raise ValueError(f"line {n}: a link row has no route_id")
            links.append(HeldLink(aid, rid, None))
            counts["link_supplemental" if rid >= SUPPLEMENTAL_ID_FLOOR else "link_mp"] += 1
        elif r["proposal"] == LEAVE and confident and _int(r.get("area_id")) is not None:
            links.append(HeldLink(aid, None, _int(r.get("area_id"))))
            counts["area_only"] += 1
        elif decision == "link":
            raise ValueError(f"line {n}: owner_decision link on a {r['proposal']} row names no route")
        else:
            counts[f"left_held_{r['proposal']}_{r['confidence']}"] += 1
    return links, no_link, counts


def kept_decisions(rows: Sequence[Mapping[str, str]],
                   answers: Mapping[int, tuple[str, str | None]]) -> tuple[list[KeptChange], Counter[str]]:
    by_id = {int(r["accident_id"]): r for r in rows}
    missing = sorted(set(answers) - set(by_id))
    if missing:
        raise ValueError(f"kept answers for accidents {missing} have no row in the kept file")
    out: list[KeptChange] = []
    counts: Counter[str] = Counter()
    for aid, (answer, name) in sorted(answers.items()):
        if answer == "keep":
            counts["keep"] += 1
            continue
        r = by_id[aid]
        rid, old = _int(r.get("route_id")), _int(r.get("old_link_id"))
        # The owner chose a named route on the page; a rerun that now picks another route is not that answer.
        if r["proposal"] != LINK or rid is None or old is None or r.get("route_name") != name:
            raise ValueError(f"kept accident {aid}: the file's pick {r.get('route_name')!r} ({r['proposal']}) is not "
                             f"the {name!r} the owner accepted")
        out.append(KeptChange(aid, old, rid))
        counts["pass_supplemental" if rid >= SUPPLEMENTAL_ID_FLOOR else "pass_mp"] += 1
    return out, counts


UPSERT_LINK_SQL = text(
    "INSERT INTO accident_legacy_links (accident_id, route_id, area_id, method, r10_version, run_id) "
    "VALUES (:a, :r, :ar, 'owner', :v, :run) ON CONFLICT (accident_id) DO UPDATE SET route_id = EXCLUDED.route_id, "
    "area_id = EXCLUDED.area_id, r10_version = EXCLUDED.r10_version, run_id = EXCLUDED.run_id, updated_at = now() "
    "WHERE accident_legacy_links.method = 'owner' AND accident_legacy_links.r10_version LIKE 'd3-%' "
    "AND (accident_legacy_links.route_id, accident_legacy_links.area_id, accident_legacy_links.r10_version) "
    "IS DISTINCT FROM (EXCLUDED.route_id, EXCLUDED.area_id, EXCLUDED.r10_version) "
    "RETURNING accident_id"
)


async def run_d3_links(conn: AsyncConnection, args: argparse.Namespace) -> dict[str, object]:
    if not args.review_file or not args.kept_file:
        raise SystemExit("d3-links needs --review-file (held proposals CSV) and --kept-file (kept proposals CSV)")
    held_rows = _read(Path(args.review_file))
    kept_rows = _read(Path(args.kept_file))
    links, no_link, held_counts = held_decisions(held_rows)
    if args.mp_only:
        # Before the supplemental catalog (0010s) is on the target: links to added routes stay held.
        waiting = [x for x in links if max(x.route_id or 0, x.area_id or 0) >= SUPPLEMENTAL_ID_FLOOR]
        links = [x for x in links if max(x.route_id or 0, x.area_id or 0) < SUPPLEMENTAL_ID_FLOOR]
        held_counts["waiting_supplemental"] = len(waiting)
    kept, kept_counts = kept_decisions(kept_rows, v2.OWNER_KEPT_ANSWERS)
    if args.mp_only:
        kept_counts["waiting_supplemental"] = sum(1 for k in kept if k.route_id >= SUPPLEMENTAL_ID_FLOOR)
        kept = [k for k in kept if k.route_id < SUPPLEMENTAL_ID_FLOOR]

    held_now = {h.accident_id for h in await load_held(conn)}
    # An accident this step already linked is no longer held (R10 treats it as decided); a rerun of the
    # same file must still find it.
    done = {int(a) for (a,) in (await conn.execute(text(
        "SELECT accident_id FROM accident_legacy_links WHERE method = 'owner' AND r10_version = :v"),
        {"v": HELD_LINK_VERSION})).all()}
    stale = sorted({x.accident_id for x in links} - held_now - done)
    if stale:
        raise ValueError(f"accidents {stale[:10]} (of {len(stale)}) are no longer held; re-run held_links_v2 first")
    routes = {x.route_id for x in links if x.route_id is not None} | {k.route_id for k in kept}
    have_routes = {int(r) for (r,) in (await conn.execute(text(
        "SELECT route_id FROM canonical_routes WHERE route_id = ANY(CAST(:ids AS bigint[]))"),
        {"ids": sorted(routes)})).all()}
    absent = sorted(routes - have_routes)
    if absent:
        raise ValueError(f"{len(absent)} linked routes are not in canonical_routes (e.g. {absent[:5]}); "
                         "apply the supplemental catalog first")
    areas = {x.area_id for x in links if x.area_id is not None}
    have_areas = {int(r) for (r,) in (await conn.execute(text(
        "SELECT area_id FROM canonical_areas WHERE area_id = ANY(CAST(:ids AS bigint[]))"), {"ids": sorted(areas)})).all()}
    if areas - have_areas:
        raise ValueError(f"{len(areas - have_areas)} linked areas are not in canonical_areas; apply the supplemental "
                         "catalog first")
    others = {int(a): m for a, m, v in (await conn.execute(text(
        "SELECT accident_id, method, r10_version FROM accident_legacy_links WHERE accident_id = ANY(CAST(:ids AS integer[]))"),
        {"ids": sorted({x.accident_id for x in links} | {k.accident_id for k in kept} | set(no_link))})).all()
        if not (m == "owner" and str(v).startswith("d3-"))}
    if others:
        raise ValueError(f"accidents {sorted(others)[:10]} already carry a non-D3 legacy link; refusing to replace it")
    d3_links = {int(a): (None if r is None else int(r), None if ar is None else int(ar), str(v))
                for a, r, ar, v in (await conn.execute(text(
                    "SELECT accident_id, route_id, area_id, r10_version FROM accident_legacy_links "
                    "WHERE method = 'owner' AND r10_version LIKE 'd3-%'"))).all()}
    current = {int(a): (None if r is None else int(r)) for a, r in (await conn.execute(text(
        "SELECT accident_id, mp_route_id FROM accidents WHERE accident_id = ANY(CAST(:ids AS integer[]))"),
        {"ids": [k.accident_id for k in kept]})).all()}
    report = ValidationReport(f"repair:{KEPT_VERSION}")
    changes: list[Change] = []
    kept_links: list[HeldLink] = []
    for k in kept:
        now = current.get(k.accident_id)
        # A cleared link counts as this step's own only when its D3 link to the same added route is there.
        if now == k.route_id or (now is None and d3_links.get(k.accident_id) == (k.route_id, None, KEPT_VERSION)):
            report.accept()
        elif now != k.old_route_id:
            report.quarantine(str(k.accident_id), "kept_link_moved")
            continue
        else:
            report.accept()
        if k.route_id >= SUPPLEMENTAL_ID_FLOOR:
            changes.append(Change(k.accident_id, "mp_route_id", None, "owner_kept_supplemental"))
            kept_links.append(HeldLink(k.accident_id, k.route_id, None))
        else:
            changes.append(Change(k.accident_id, "mp_route_id", k.route_id, "owner_kept"))
    if report.quarantined_total() and args.apply:
        raise ValueError("kept links changed since the kept file was written; refusing to apply")
    result = await run_step(conn, step="d3-links", rule_version=KEPT_VERSION, changes=changes, report=report,
                            apply=bool(args.apply))
    summary = result | {"held": dict(sorted(held_counts.items())), "kept": dict(sorted(kept_counts.items())),
                        "held_rows_in_file": len(held_rows), "held_now": len(held_now), "held_linked_before": len(done)}
    if not args.apply:
        return summary
    run_id = uuid.UUID(str(result["run_id"]))
    written = unchanged = 0
    for x, version in [*((x, HELD_LINK_VERSION) for x in links), *((x, KEPT_VERSION) for x in kept_links)]:
        got = (await conn.execute(UPSERT_LINK_SQL, {"a": x.accident_id, "r": x.route_id, "ar": x.area_id, "v": version,
                                                    "run": run_id})).first()
        if got is not None:
            written += 1
        elif d3_links.get(x.accident_id) == (x.route_id, x.area_id, version):
            unchanged += 1
        else:
            raise ValueError(f"accident {x.accident_id}: a non-D3 legacy link appeared while this ran")
    deleted = (await conn.execute(text(
        "DELETE FROM accident_legacy_links WHERE accident_id = ANY(CAST(:ids AS integer[])) AND method = 'owner' "
        "AND r10_version LIKE 'd3-%'"), {"ids": no_link})).rowcount if no_link else 0
    return summary | {"legacy_links_written": written, "legacy_links_unchanged": unchanged,
                      "legacy_links_removed": deleted}
