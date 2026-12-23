"""mf-tags-import: the owner's reviewed story-record death counts into internal.story_death_tags,
which 0015's accidents_clean reads (owner ruling 2026-12-22: "An agent reads the ~52 stories and
tags those that clearly say two or more died").

The file is the agent's tag sheet with the owner's column filled: every row carries `owner_check`
`ok` (take the agent's verdict), `tag` or `no`; an `unclear` verdict needs `tag` or `no`. A blank
answer fails the whole file, so an unread row is never taken as a yes. `owner_deaths` overrides the
agent's `deaths_stated`. Only the file's rows are decided: an accident absent from the file keeps
any tag it already holds (withdraw one with a `no` row and `--overwrite`)."""

from __future__ import annotations

import argparse
import csv
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.data.repair.sources import source_family

RULE_VERSION = "mf-tags-v1"
MIN_DEATHS = 2
VERDICTS = frozenset({"tag", "no", "unclear"})
OWNER_CHECKS = frozenset({"ok", "tag", "no"})
# Story sources only: a park-service record is one decedent and is already counted by 0014.
STORY_FAMILIES = frozenset({"aac", "avalanche"})


@dataclass(frozen=True)
class Ruling:
    accident_id: int
    tag: bool
    deaths: int | None


def _int(raw: str, what: str, where: str) -> int | None:
    raw = raw.strip()
    if not raw:
        return None
    if not raw.isdecimal():
        raise ValueError(f"{where}: {what} must be a whole number, got {raw!r}")
    return int(raw)


def read_rulings(path: Path) -> dict[int, Ruling]:
    rulings: dict[int, Ruling] = {}
    with path.open(newline="", encoding="utf-8-sig") as fh:
        for number, row in enumerate(csv.DictReader(fh), start=1):
            where = f"{path.name} row {number}"
            accident_id = _int(row.get("accident_id") or "", "accident_id", where)
            if accident_id is None:
                raise ValueError(f"{where}: accident_id is blank")
            if accident_id in rulings:
                raise ValueError(f"{where}: duplicate accident_id {accident_id}")
            verdict = (row.get("verdict") or "").strip().lower()
            if verdict not in VERDICTS:
                raise ValueError(f"{where}: verdict must be one of {sorted(VERDICTS)}, got {verdict!r}")
            check = (row.get("owner_check") or "").strip().lower()
            if check not in OWNER_CHECKS:
                raise ValueError(f"{where}: owner_check must be one of {sorted(OWNER_CHECKS)}, got {check!r}")
            if check == "ok" and verdict == "unclear":
                raise ValueError(f"{where}: an unclear verdict needs owner_check tag or no, not ok")
            tag = check == "tag" or (check == "ok" and verdict == "tag")
            owner_deaths = _int(row.get("owner_deaths") or "", "owner_deaths", where)
            deaths = owner_deaths if owner_deaths is not None else _int(
                row.get("deaths_stated") or "", "deaths_stated", where)
            if tag and (deaths is None or deaths < MIN_DEATHS):
                raise ValueError(f"{where}: a tag needs {MIN_DEATHS} or more deaths (owner_deaths), got {deaths}")
            rulings[accident_id] = Ruling(accident_id, tag, deaths if tag else None)
    return rulings


MULTI_FATAL_SQL = "SELECT count(*) FROM accidents_clean WHERE severity_level = 'multi_fatal'"


async def run_mf_tags_import(conn: AsyncConnection, args: argparse.Namespace) -> dict[str, object]:
    if not args.review_file:
        raise SystemExit("mf-tags-import needs --review-file")
    rulings = read_rulings(Path(args.review_file))
    ids = sorted(rulings)
    sources = {
        int(i): s for i, s in (await conn.execute(
            text("SELECT accident_id, source FROM accidents WHERE accident_id = ANY(:ids)"), {"ids": ids})).all()
    }
    if missing := [i for i in ids if i not in sources]:
        raise ValueError(f"accident id(s) not found: {missing[:10]}")
    if not_story := [i for i in ids if source_family(sources[i]) not in STORY_FAMILIES]:
        raise ValueError(f"not a story record (AAC or avalanche): {not_story[:10]}")
    held = {
        int(i): int(d) for i, d in (await conn.execute(
            text("SELECT accident_id, deaths FROM internal.story_death_tags WHERE accident_id = ANY(:ids)"),
            {"ids": ids})).all()
    }
    insert = sorted(i for i, r in rulings.items() if r.tag and i not in held)
    update = sorted(i for i, r in rulings.items() if r.tag and i in held and held[i] != r.deaths)
    remove = sorted(i for i, r in rulings.items() if not r.tag and i in held)
    # A changed or withdrawn tag replaces an owner decision already applied: asked for, never silent.
    if (update or remove) and not args.overwrite:
        raise ValueError(
            f"{len(update)} tag(s) would change and {len(remove)} be removed, e.g. {(update + remove)[:5]}; "
            "pass --overwrite to replace them"
        )
    before = (await conn.execute(text(MULTI_FATAL_SQL))).scalar_one()
    # The writes always run, inside a savepoint a dry run rolls back, so the dry run reports the
    # exact multi_fatal count the apply would leave.
    savepoint = await conn.begin_nested()
    for i in insert + update:
        await conn.execute(text(
            "INSERT INTO internal.story_death_tags (accident_id, deaths, decided_by, rule_version) "
            "VALUES (:i, :d, 'owner', :v) ON CONFLICT (accident_id) DO UPDATE SET "
            "deaths = EXCLUDED.deaths, rule_version = EXCLUDED.rule_version, decided_at = now()"),
            {"i": i, "d": rulings[i].deaths, "v": RULE_VERSION})
    if remove:
        await conn.execute(text("DELETE FROM internal.story_death_tags WHERE accident_id = ANY(:ids)"),
                           {"ids": remove})
    after = (await conn.execute(text(MULTI_FATAL_SQL))).scalar_one()
    if args.apply:
        await savepoint.commit()
    else:
        await savepoint.rollback()
    counts = Counter("tag" if r.tag else "no" for r in rulings.values())
    return {
        "mode": "apply" if args.apply else "dry_run", "rule_version": RULE_VERSION,
        "rows": len(rulings), "tag": counts["tag"], "no": counts["no"],
        "inserted": len(insert), "updated": update, "removed": remove,
        "unchanged": sum(1 for i, r in rulings.items() if r.tag and held.get(i) == r.deaths),
        "multi_fatal_before": int(before), "multi_fatal_after": int(after),
    }
