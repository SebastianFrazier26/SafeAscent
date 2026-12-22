"""Supplemental routes merged into the catalog (owner ruling 2026-12-21: "Merge into the main list").

Routes the MP copy lacks at a usable place (filed under a state with no crag, or missing at the
crag an accident names) are researched from public sources, reviewed by the owner, and kept in
the committed `data/manual/supplemental_routes.csv`: never Mountain Project data, never an MP id,
one public source per row. This job loads that file into canonical_areas/canonical_routes under
ids at or above SUPPLEMENTAL_ID_FLOOR (migration 0010s): each route sits on its own supplemental
area, a child of the state root, at the coordinates its source gives. Names and facts go to
supplemental_areas/supplemental_routes, never to the MP tables.

`plan` (the default) reads and reports; `apply` writes, as `ingest`, in one transaction with its
source_ingest_log row, and is an owner-present step. Re-running is idempotent (rows whose facts
are unchanged are skipped). A row is withdrawn by setting its status, never by deleting it: the
route stays, unscorable, because accident links may name it. mp_catalog refresh never touches
these ids, and its scorable-drop guard counts MP rows only.

    uv run python -m app.pipelines.supplemental_catalog plan|apply --file ../data/manual/supplemental_routes.csv
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import json
import re
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.catalog_ids import SUPPLEMENTAL_ID_FLOOR
from app.pipelines.grid import point_key
from app.pipelines.ingest_log import finish_run, start_run
from app.pipelines.validate import ValidationReport, in_us

SOURCE = "supplemental_catalog"
TYPE_RULE_VERSION = "rt-supp-v1"
CATALOG_VERSION = "cat-supp-v1"
TYPE_GROUPS = frozenset({"sport", "trad", "alpine", "ice", "mixed", "rock"})
STATUSES = frozenset({"active", "withdrawn"})
US_STATE_CODES = frozenset({
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA",
    "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR",
    "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
})
# The supplemental list exists to stay independent of Mountain Project; OpenBeta mirrors MP data.
BANNED_HOST_WORDS = ("mountainproject", "openbeta")
COLUMNS = ("route_id", "supp_id", "route_name", "aliases", "area_id", "area_name", "state_code", "lat", "lon", "coord_of",
           "type_group", "grade", "source_url", "researched_on", "status", "check", "review_version", "note")
_ID = re.compile(r"^\d{10,18}$")


@dataclass(frozen=True)
class SuppRoute:
    # None: an area-only row (owner 2026-12-21: "file it as an area with no grade", or a crag kept after
    # its route was dropped). It loads the area and no route.
    route_id: int | None
    supp_id: str
    name: str
    aliases: tuple[str, ...]
    area_id: int
    area_name: str
    state_code: str
    lat: float
    lon: float
    coord_of: str
    type_group: str
    grade: str | None
    source_url: str
    researched_on: date
    status: str
    check: bool
    review_version: str


def _source_ok(url: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and bool(host) and not any(w in host for w in BANNED_HOST_WORDS)


def parse_rows(rows: Sequence[Mapping[str, str]], where: str = "file") -> list[SuppRoute]:
    """Validate the reviewed CSV whole: any bad row rejects the file, so a half-valid file never loads."""
    out: list[SuppRoute] = []
    problems: list[str] = []
    for n, raw in enumerate(rows, start=1):
        row = {k: (v or "").strip() for k, v in raw.items()}
        at = f"{where} row {n}"
        try:
            area_only = not row.get("route_id") and not row.get("route_name")
            for col in ("area_id",) if area_only else ("route_id", "area_id"):
                if not _ID.match(row.get(col, "")) or int(row[col]) < SUPPLEMENTAL_ID_FLOOR:
                    raise ValueError(f"{col} {row.get(col)!r} is not an id at or above {SUPPLEMENTAL_ID_FLOOR}")
            if not row.get("supp_id") or not (area_only or row.get("route_name")) or not row.get("area_name"):
                raise ValueError("supp_id, route_name (blank with route_id for an area-only row) and area_name are required")
            if row.get("state_code") not in US_STATE_CODES:
                raise ValueError(f"state_code {row.get('state_code')!r} is not a US state")
            lat, lon = float(row["lat"]), float(row["lon"])
            if not in_us(lat, lon):
                raise ValueError(f"({lat}, {lon}) is outside the US")
            if row.get("type_group") not in TYPE_GROUPS:
                raise ValueError(f"type_group {row.get('type_group')!r} not in {sorted(TYPE_GROUPS)}")
            urls = [u.strip() for u in row.get("source_url", "").split(" ") if u.strip()]
            if not urls or not all(_source_ok(u) for u in urls):
                raise ValueError("source_url must be one or more https URLs, none from Mountain Project or OpenBeta")
            if any(w in " ".join(row.values()).lower().replace(" ", "") for w in BANNED_HOST_WORDS):
                raise ValueError("Mountain Project or OpenBeta named in the row")
            if row.get("status") not in STATUSES:
                raise ValueError(f"status {row.get('status')!r} not in {sorted(STATUSES)}")
            if row.get("check") not in ("yes", "no"):
                raise ValueError("check must be yes or no")
            if not row.get("review_version"):
                raise ValueError("review_version is required")
            aliases = tuple(sorted({a.strip() for a in row.get("aliases", "").split(";") if a.strip()}))
            out.append(SuppRoute(None if area_only else int(row["route_id"]), row["supp_id"], row.get("route_name", ""),
                                 aliases, int(row["area_id"]),
                                 row["area_name"], row["state_code"], lat, lon, row.get("coord_of", ""),
                                 row["type_group"], row.get("grade") or None, " ".join(urls),
                                 date.fromisoformat(row["researched_on"]), row["status"], row["check"] == "yes",
                                 row["review_version"]))
        except (KeyError, ValueError) as exc:
            problems.append(f"{at}: {exc}")
    for label, keys in (("route_id", [str(r.route_id) for r in out if r.route_id is not None]),
                        ("supp_id", [r.supp_id for r in out])):
        dupes = [k for k, c in Counter(keys).items() if c > 1]
        if dupes:
            problems.append(f"duplicate {label}: {dupes[:5]}")
    if set(r.route_id for r in out) & set(r.area_id for r in out):
        problems.append("a route_id is also used as an area_id")
    areas: dict[int, tuple[str, str, float, float]] = {}
    for r in out:
        fact = (r.area_name, r.state_code, r.lat, r.lon)
        if areas.setdefault(r.area_id, fact) != fact:
            problems.append(f"area {r.area_id} has differing name, state or point across rows")
    if problems:
        raise ValueError("; ".join(problems))
    return out


def read_file(path: Path) -> list[SuppRoute]:
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        missing = set(COLUMNS) - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{path.name}: missing columns {sorted(missing)}")
        return parse_rows(list(reader), path.name)


def selected(routes: Sequence[SuppRoute], include_check: bool) -> list[SuppRoute]:
    """Rows still marked 'check' (a fact rests on a snippet or is missing) load only when asked."""
    return [r for r in routes if include_check or not r.check]


def _sha(*parts: object) -> str:
    return hashlib.sha256(json.dumps([str(p) for p in parts]).encode()).hexdigest()


def area_rows(routes: Sequence[SuppRoute], roots: Mapping[str, int]) -> list[dict[str, object]]:
    """One canonical area per supplemental area: a child of its state root, own point."""
    seen: dict[int, dict[str, object]] = {}
    for r in routes:
        if r.area_id in seen:
            continue
        if r.state_code not in roots:
            raise ValueError(f"no state root area for {r.state_code} in canonical_areas")
        root = roots[r.state_code]
        seen[r.area_id] = {
            "area_id": r.area_id, "name": r.area_name, "state_code": r.state_code, "lat": r.lat, "lon": r.lon,
            "coord_of": r.coord_of, "source_url": r.source_url, "review_version": r.review_version,
            "parent_id": root, "path": f"{root}.{r.area_id}", "point_key": point_key(r.lat, r.lon),
            "sha": _sha(r.area_name, r.state_code, r.lat, r.lon, r.coord_of, r.source_url, root),
        }
    return list(seen.values())


def route_rows(routes: Sequence[SuppRoute]) -> list[dict[str, object]]:
    return [{
        "route_id": r.route_id, "supp_id": r.supp_id, "name": r.name, "aliases": list(r.aliases), "area_id": r.area_id,
        "type_group": r.type_group,
        "grade": r.grade, "source_url": r.source_url, "researched_on": r.researched_on, "status": r.status,
        "review_version": r.review_version, "scorable": r.status == "active",
        "reason": None if r.status == "active" else "withdrawn",
        "sha": _sha(r.supp_id, r.name, r.aliases, r.area_id, r.type_group, r.grade, r.source_url, r.researched_on,
                    r.status),
    } for r in routes if r.route_id is not None]


ROOTS_SQL = text("SELECT state_code, area_id FROM canonical_areas WHERE depth = 1 AND tree_status = 'us' "
                 "AND area_id < :floor")
STORED_SQL = text("SELECT route_id, facts_sha256 FROM supplemental_routes")
STORED_AREAS_SQL = text("SELECT area_id, facts_sha256 FROM supplemental_areas")

SUPP_AREA_UPSERT = text("""
INSERT INTO supplemental_areas AS s (area_id, name, state_code, lat, lon, coord_of, source_url, review_version, facts_sha256)
VALUES (:area_id, :name, :state_code, :lat, :lon, :coord_of, :source_url, :review_version, :sha)
ON CONFLICT (area_id) DO UPDATE SET name = EXCLUDED.name, state_code = EXCLUDED.state_code, lat = EXCLUDED.lat,
  lon = EXCLUDED.lon, coord_of = EXCLUDED.coord_of, source_url = EXCLUDED.source_url,
  review_version = EXCLUDED.review_version, facts_sha256 = EXCLUDED.facts_sha256, updated_at = now()
WHERE s.facts_sha256 IS DISTINCT FROM EXCLUDED.facts_sha256
""")
CANON_AREA_UPSERT = text("""
INSERT INTO canonical_areas AS c (area_id, parent_id, path, depth, tree_status, state_code, lat, lon, coord_precision,
  coord_source_id, point_key, catalog_version, run_id)
VALUES (:area_id, :parent_id, CAST(:path AS ltree), 2, 'us', :state_code, :lat, :lon, 'own', :area_id, :point_key,
  :v, :run)
ON CONFLICT (area_id) DO UPDATE SET parent_id = EXCLUDED.parent_id, path = EXCLUDED.path, state_code = EXCLUDED.state_code,
  lat = EXCLUDED.lat, lon = EXCLUDED.lon, point_key = EXCLUDED.point_key, catalog_version = EXCLUDED.catalog_version,
  run_id = EXCLUDED.run_id, updated_at = now()
WHERE (c.parent_id, c.path, c.state_code, c.lat, c.lon, c.point_key)
  IS DISTINCT FROM (EXCLUDED.parent_id, EXCLUDED.path, EXCLUDED.state_code, EXCLUDED.lat, EXCLUDED.lon, EXCLUDED.point_key)
""")
SUPP_ROUTE_UPSERT = text("""
INSERT INTO supplemental_routes AS s (route_id, supp_id, name, aliases, area_id, type_group, grade, source_url,
  researched_on, status, review_version, facts_sha256)
VALUES (:route_id, :supp_id, :name, CAST(:aliases AS text[]), :area_id, :type_group, :grade, :source_url, :researched_on,
  :status, :review_version, :sha)
ON CONFLICT (route_id) DO UPDATE SET supp_id = EXCLUDED.supp_id, name = EXCLUDED.name, aliases = EXCLUDED.aliases,
  area_id = EXCLUDED.area_id,
  type_group = EXCLUDED.type_group, grade = EXCLUDED.grade, source_url = EXCLUDED.source_url,
  researched_on = EXCLUDED.researched_on, status = EXCLUDED.status, review_version = EXCLUDED.review_version,
  facts_sha256 = EXCLUDED.facts_sha256, updated_at = now()
WHERE s.facts_sha256 IS DISTINCT FROM EXCLUDED.facts_sha256
""")
CANON_ROUTE_UPSERT = text("""
INSERT INTO canonical_routes AS c (route_id, area_id, type_group, is_boulder, disciplines, type_rule_version, scorable,
  unscorable_reason, facts_sha256, catalog_version, run_id)
VALUES (:route_id, :area_id, :type_group, false, ARRAY[:type_group], :rv, :scorable, :reason, :sha, :v, :run)
ON CONFLICT (route_id) DO UPDATE SET area_id = EXCLUDED.area_id, type_group = EXCLUDED.type_group,
  disciplines = EXCLUDED.disciplines, type_rule_version = EXCLUDED.type_rule_version, scorable = EXCLUDED.scorable,
  unscorable_reason = EXCLUDED.unscorable_reason, facts_sha256 = EXCLUDED.facts_sha256,
  catalog_version = EXCLUDED.catalog_version, run_id = EXCLUDED.run_id, updated_at = now()
WHERE c.facts_sha256 IS DISTINCT FROM EXCLUDED.facts_sha256
""")


@dataclass
class PlanResult:
    counts: dict[str, object]
    areas: list[dict[str, object]]
    routes: list[dict[str, object]]


def diff(areas: Sequence[Mapping[str, object]], routes: Sequence[Mapping[str, object]],
         stored_areas: Mapping[int, str], stored_routes: Mapping[int, str]) -> dict[str, object]:
    def kind(rid: object, sha: object, stored: Mapping[int, str]) -> str:
        key = int(str(rid))
        return "new" if key not in stored else ("unchanged" if stored[key] == sha else "changed")

    in_file = {int(str(r["route_id"])) for r in routes}
    return {
        "areas": dict(Counter(kind(a["area_id"], a["sha"], stored_areas) for a in areas)),
        "routes": dict(Counter(kind(r["route_id"], r["sha"], stored_routes) for r in routes)),
        "routes_withdrawn_in_file": sum(1 for r in routes if r["status"] == "withdrawn"),
        # A stored row missing from the file is reported, never deleted: withdraw it in the file instead.
        "stored_not_in_file": len(set(stored_routes) - in_file),
    }


async def plan(conn: AsyncConnection, routes: Sequence[SuppRoute]) -> PlanResult:
    roots = {str(s): int(i) for s, i in (await conn.execute(ROOTS_SQL, {"floor": SUPPLEMENTAL_ID_FLOOR})).all()}
    areas, rows = area_rows(routes, roots), route_rows(routes)
    stored_routes = {int(i): str(s) for i, s in (await conn.execute(STORED_SQL)).all()}
    stored_areas = {int(i): str(s) for i, s in (await conn.execute(STORED_AREAS_SQL)).all()}
    return PlanResult(diff(areas, rows, stored_areas, stored_routes) | {"rows": len(rows)}, areas, rows)


async def apply(engine: AsyncEngine, routes: Sequence[SuppRoute], file_sha: str) -> dict[str, object]:
    async with engine.begin() as conn:
        result = await plan(conn, routes)
        run_id = await start_run(conn, source=SOURCE, window_start=None, window_end=None, content_sha256=file_sha)
        params = {"v": CATALOG_VERSION, "run": run_id, "rv": TYPE_RULE_VERSION}
        for a in result.areas:
            await conn.execute(SUPP_AREA_UPSERT, a)
            await conn.execute(CANON_AREA_UPSERT, a | params)
        for r in result.routes:
            await conn.execute(SUPP_ROUTE_UPSERT, r)
            await conn.execute(CANON_ROUTE_UPSERT, r | params)
        report = ValidationReport(SOURCE)
        for _ in result.routes:
            report.accept()
        await finish_run(conn, run_id, status="ok", report=report, rows_upserted=len(result.routes),
                         rule_version=f"{CATALOG_VERSION}/{TYPE_RULE_VERSION}")
        return result.counts | {"run_id": str(run_id)}


def cli() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.pipelines.supplemental_catalog")
    parser.add_argument("step", choices=["plan", "apply"])
    parser.add_argument("--file", required=True, help="the reviewed data/manual/supplemental_routes.csv")
    parser.add_argument("--include-check", action="store_true", help="also load rows still marked check=yes")
    args = parser.parse_args()
    path = Path(args.file)
    routes = selected(read_file(path), bool(args.include_check))
    file_sha = hashlib.sha256(path.read_bytes()).hexdigest()
    from app.pipelines.db import ingest_engine

    async def go() -> dict[str, object]:
        engine = ingest_engine()
        try:
            if args.step == "apply":
                return await apply(engine, routes, file_sha)
            async with engine.connect() as conn:
                await conn.execute(text("SET TRANSACTION READ ONLY"))
                try:
                    return (await plan(conn, routes)).counts
                finally:
                    await conn.rollback()
        finally:
            await engine.dispose()

    try:
        print(json.dumps(asyncio.run(go()) | {"step": args.step, "file_sha256": file_sha}, sort_keys=True, default=str))
    except ValueError as exc:
        print(json.dumps({"status": "rejected", "problem": str(exc)}))
        sys.exit(1)


if __name__ == "__main__":
    cli()
