"""D3 review of the legacy route links R3 holds (owner ruling 2026-12-21).

R10 never links an accident whose latest R3 link revision is a clear (`r3_unlinked`,
`r3_unlinked_mismatch`), and never lists it in `internal.r10_unresolved`, so no later step saw
these rows. This pass PROPOSES, per held accident, either a catalog route or "leave unlinked",
with a confidence and a one-line reason, into a gitignored review CSV. It never writes the
database: the CLI runs as the read-only `analyst` role inside a READ ONLY transaction that is
rolled back. Applying any proposal is a later, owner-present step.

Run from backend/ with the runbook helpers sourced (ANALYSTMOD refuses unless TARGET_HOST is a
Neon branch host or `production`, retargets the analyst URL, and sets DATABASE_URL, which Settings
requires):
    TARGET_HOST=<branch host> ANALYSTMOD app.data.repair.held_links --out ../data/review/<name>.csv
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypeVar

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.pool import NullPool

from app.data.repair import review
from app.data.repair.geocode import STATE_CONTRADICTION, _state_level_routes, foreign_state
from app.data.repair.legacy_links import _legacy_id, _legacy_rows, load_holds
from app.pipelines.gnis import state_code
from app.pipelines.textsim import jaro_winkler, normalize_text, place_key

HELD_VERSION = "d3-held-v1"
PLACE_MATCH = 0.93
# A place that holds more routes than this (Yosemite Valley, a whole national park) narrows a name
# too little for a confident link on its own.
BROAD_AREA_ROUTES = 500
# A route name made only of these words ("East Face", "Standard Route") exists on many peaks.
_GENERIC_NAME_WORDS = frozenset({
    "north", "south", "east", "west", "northeast", "northwest", "southeast", "southwest", "ne", "nw", "se", "sw",
    "face", "ridge", "buttress", "couloir", "gully", "arete", "rib", "standard", "normal", "unnamed", "direct",
    "chimney", "crack", "dihedral", "corner", "left", "right", "center", "central", "upper", "lower", "main",
})
# Words that say "this is a route" rather than which one ("West Buttress route").
_ROUTE_FILLER = frozenset({"route", "the", "via"})
# MP area names sometimes carry trailing page counters ("Fixture Park12/34/5,678").
_AREA_JUNK = re.compile(r"[\d][\d,/]*$")
_APOSTROPHE = re.compile(r"[’']")
# geocode.GNIS_ALIASES' Denali entry, as a place key: records say "Mount McKinley", MP says "Denali".
_PLACE_ALIASES = {"mckinley": "denali"}

HIGH, LOW = "high", "low"
LINK, LEAVE = "link", "leave_unlinked"


@dataclass(frozen=True)
class HeldRow:
    accident_id: int
    hold: str
    r3_method: str | None
    state: str | None
    place_text: str
    route_text: str | None
    legacy_name: str | None
    cleared_id: int | None
    legacy_mp_id: int | None


@dataclass(frozen=True)
class CatalogRoute:
    route_id: int
    name: str
    state_code: str | None
    area_names: tuple[str, ...]
    state_level: bool
    area_sizes: tuple[int, ...] = ()


@dataclass(frozen=True)
class Proposal:
    accident_id: int
    action: str
    route_id: int | None
    confidence: str
    reason: str
    candidates: tuple[int, ...] = field(default=())


def name_key(value: str | None) -> str:
    tokens = normalize_text(_APOSTROPHE.sub("", value or "")).split()
    kept = [t for t in tokens if t not in _ROUTE_FILLER]
    return " ".join(kept or tokens)


def record_route(row: HeldRow) -> str:
    """The record's own route text; the legacy route's name only when the record has none, because in a
    mismatch the legacy route is itself the suspect link."""
    return name_key(row.route_text) or name_key(row.legacy_name)


def name_matches(row: HeldRow, route: CatalogRoute) -> bool:
    # Exact keys only: Jaro-Winkler's prefix bonus scores "West Buttress" against "West Face" above 0.9.
    key = record_route(row)
    return bool(key) and key == name_key(route.name)


def generic_name(key: str) -> bool:
    return bool(key) and all(t in _GENERIC_NAME_WORDS for t in key.split())


def place_text(*parts: str | None) -> str:
    seen: list[str] = []
    for part in parts:
        for seg in (part or "").split(","):
            seg = seg.strip()
            if seg and seg.lower() not in (s.lower() for s in seen):
                seen.append(seg)
    return ", ".join(seen)


def _place_keys(text_value: str) -> set[str]:
    keys = set()
    for part in text_value.split(","):
        key = place_key(part)
        keys.add(_PLACE_ALIASES.get(key, key))
    keys.discard("")
    return keys


def clean_area_name(name: str) -> str:
    return _AREA_JUNK.sub("", name).strip()


def area_key(name: str) -> str:
    key = place_key(clean_area_name(name))
    return _PLACE_ALIASES.get(key, key)


def _same_place(key: str, area: str) -> bool:
    if key == area or jaro_winkler(key, area) >= PLACE_MATCH:
        return True
    # Whole-token containment, so "longs" matches "longs peak area" but "rock" matches nothing short.
    short, long_ = sorted((key.split(), area.split()), key=len)
    return len(" ".join(short)) >= 5 and _contains(long_, short)


def place_hit(row: HeldRow, route: CatalogRoute) -> tuple[str, int] | None:
    """(record place segment, routes under the matched MP area) for the most specific of the route's areas
    (state root excluded) that the record names, or None."""
    keys = sorted(_place_keys(row.place_text))
    sizes = route.area_sizes or (0,) * len(route.area_names)
    hits = [(size, key) for name, size in zip(route.area_names, sizes) if (area := area_key(name))
            for key in keys if _same_place(key, area)]
    if not hits:
        return None
    size, key = min(hits)
    return key, size


def place_match(row: HeldRow, route: CatalogRoute) -> str | None:
    hit = place_hit(row, route)
    return hit[0] if hit else None


def last_place(row: HeldRow) -> str:
    parts = [p for p in row.place_text.split(",") if place_key(p)]
    if not parts:
        return ""
    key = place_key(parts[-1])
    return _PLACE_ALIASES.get(key, key)


def _contains(haystack: Sequence[str], needle: Sequence[str]) -> bool:
    n = len(needle)
    return any(list(haystack[i:i + n]) == list(needle) for i in range(len(haystack) - n + 1))


def state_relation(row: HeldRow, route: CatalogRoute) -> str:
    if not (row.state or "").strip():
        return "unknown"
    if foreign_state(row.state) is not None:
        return "foreign"
    code = state_code(row.state)
    if code is None:
        return "unmapped"
    return "same" if code == route.state_code else "other"


def _where(route: CatalogRoute) -> str:
    area = clean_area_name(route.area_names[-1]) if route.area_names else "no area"
    return f"'{route.name}' ({area}, {route.state_code or '??'})"


def propose(row: HeldRow, candidates: Sequence[CatalogRoute],
            known_places: Mapping[str, frozenset[str]] | None = None) -> Proposal:
    """known_places: per state code, the area keys our MP copy holds, to tell "the place is in MP and
    this route is not under it" from "the place itself is missing from our MP copy"."""
    ids = tuple(c.route_id for c in candidates)
    hits = {c.route_id: place_hit(row, c) for c in candidates}
    scored = [(c, name_matches(row, c), place_match(row, c), state_relation(row, c)) for c in candidates]
    good = [(c, p) for c, n, p, s in scored if n and p and s == "same" and not c.state_level]
    if len(good) == 1:
        c, p = good[0]
        size = (hits[c.route_id] or ("", 0))[1]
        if generic_name(record_route(row)):
            return Proposal(row.accident_id, LINK, c.route_id, LOW,
                            f"Matches {_where(c)} by name, place ('{p}') and state, but '{c.name}' is a common "
                            "route name.", ids)
        if size > BROAD_AREA_ROUTES:
            return Proposal(row.accident_id, LINK, c.route_id, LOW,
                            f"Matches {_where(c)} by name and state; the only place match is the broad "
                            f"'{p}' ({size} routes).", ids)
        return Proposal(row.accident_id, LINK, c.route_id, HIGH,
                        f"Route name, place ('{p}') and state all match {_where(c)}.", ids)
    if good:
        c, p = good[0]
        return Proposal(row.accident_id, LINK, c.route_id, LOW,
                        f"{len(good)} MP routes match name, place and state; first is {_where(c)}.", ids)
    blank = [(c, p) for c, n, p, s in scored if n and p and s == "unknown" and not c.state_level]
    if blank:
        c, p = blank[0]
        return Proposal(row.accident_id, LINK, c.route_id, LOW,
                        f"No state in the record, but route name and place ('{p}') match {_where(c)}; "
                        "rule r3-v7 d1 keeps blank-state rows unlinked.", ids)
    near = [c for c, n, p, s in scored if n and s == "same" and not c.state_level]
    if near:
        spot = last_place(row)
        code = near[0].state_code or ""
        # Exact keys only: containment would find "el capitan" inside an unrelated "El Capitan Trail".
        located = bool(spot) and spot in (known_places or {}).get(code, frozenset())
        if located:
            return Proposal(row.accident_id, LEAVE, None, HIGH,
                            f"'{spot}' is in MP for {code}, but no '{near[0].name}' is filed under it; the "
                            f"same-name routes are elsewhere (e.g. {_where(near[0])}).", ids)
        return Proposal(row.accident_id, LEAVE, None, LOW,
                        f"'{spot or row.place_text}' is not an area in our MP copy for {code}, so the right route "
                        f"may be missing; same-name routes are elsewhere (e.g. {_where(near[0])}).", ids)
    level = [c for c, n, p, s in scored if n and s in ("same", "unknown") and c.state_level]
    if level:
        return Proposal(row.accident_id, LEAVE, None, HIGH,
                        f"Only match is {_where(level[0])}, filed in MP with no crag below the state; "
                        "rule r3-v7 d2 keeps such links off.", ids)
    return Proposal(row.accident_id, LEAVE, None, HIGH, _why_not(row, scored), ids)


def _why_not(row: HeldRow, scored: Sequence[tuple[CatalogRoute, bool, str | None, str]]) -> str:
    if not scored:
        return "No catalog route to check (the old link's route is not in the catalog)."
    c, named, _, rel = scored[0]
    if rel == "foreign":
        return f"The record's state ('{row.state}') is outside the US; old link was {_where(c)}."
    if rel == "other":
        return f"Old link {_where(c)} is in another state than the record ('{row.state}')."
    if not named:
        return f"Old link {_where(c)} does not carry the record's route name ('{record_route(row)}')."
    return f"No state in the record and its place ('{row.place_text}') does not match old link {_where(c)}."


def candidate_ids(row: HeldRow, by_name: Mapping[tuple[str, str], Sequence[int]], catalog: Mapping[int, object]) -> list[int]:
    """The old link, the legacy route's own MP id, then same-name routes in the record's state."""
    out: list[int] = []
    for rid in (row.cleared_id, row.legacy_mp_id):
        if rid is not None and rid in catalog and rid not in out:
            out.append(rid)
    code = state_code(row.state) if foreign_state(row.state) is None else None
    if code and record_route(row):
        for rid in by_name.get((code, record_route(row)), ()):
            if rid not in out:
                out.append(rid)
    return out


def name_index(routes: Iterable[CatalogRoute]) -> dict[tuple[str, str], list[int]]:
    idx: dict[tuple[str, str], list[int]] = defaultdict(list)
    for r in routes:
        if r.state_code:
            idx[(r.state_code, name_key(r.name))].append(r.route_id)
    return idx


def known_places(routes: Iterable[CatalogRoute]) -> dict[str, frozenset[str]]:
    out: dict[str, set[str]] = defaultdict(set)
    for r in routes:
        if r.state_code:
            out[r.state_code].update(k for k in (area_key(a) for a in r.area_names) if k)
    return {k: frozenset(v) for k, v in out.items()}


def propose_all(rows: Sequence[HeldRow], catalog: Mapping[int, CatalogRoute]) -> list[Proposal]:
    idx = name_index(catalog.values())
    places = known_places(catalog.values())
    return [propose(r, [catalog[i] for i in candidate_ids(r, idx, catalog)], places) for r in rows]


HELD_TEXT_SQL = text(
    "SELECT a.accident_id, a.state, a.mountain, a.location, a.route, r.name FROM accidents a "
    "LEFT JOIN routes r ON r.route_id = a.route_id WHERE a.accident_id = ANY(CAST(:ids AS integer[]))"
)
R3_METHOD_SQL = text(
    "SELECT DISTINCT ON (accident_id) accident_id, method FROM internal.accident_revisions "
    "WHERE field = 'mp_route_id' AND rule_version LIKE 'r3-v%' ORDER BY accident_id, id DESC"
)
CATALOG_SQL = text(
    "SELECT c.route_id, m.name, a.state_code, a.path::text FROM canonical_routes c "
    "JOIN canonical_areas a ON a.area_id = c.area_id JOIN mp_routes m ON m.mp_route_id = c.route_id "
    "WHERE NOT c.is_boulder"
)
AREA_NAMES_SQL = text("SELECT mp_id, name FROM mp_locations")


async def load_held(conn: AsyncConnection) -> list[HeldRow]:
    """Exactly the rows R10 holds (legacy_links.load_holds, the object run_r10 reads)."""
    rows = {r.accident_id: r for r in await _legacy_rows(conn)}
    holds = await load_holds(conn, list(rows.values()))
    methods = {int(a): m for a, m in (await conn.execute(R3_METHOD_SQL)).all()}
    texts = {int(a): (s, m, loc, rt, ln) for a, s, m, loc, rt, ln in
             (await conn.execute(HELD_TEXT_SQL, {"ids": sorted(holds.held)})).all()}
    out = []
    for aid in sorted(holds.held):
        s, m, loc, rt, ln = texts[aid]
        out.append(HeldRow(aid, holds.held[aid], methods.get(aid), s, place_text(m, loc), rt, ln,
                           _legacy_id(holds.cleared.get(aid)), _legacy_id(rows[aid].legacy_mp_id)))
    return out


async def load_catalog(conn: AsyncConnection) -> dict[int, CatalogRoute]:
    names = {int(i): str(n or "") for i, n in (await conn.execute(AREA_NAMES_SQL)).all()}
    level = await _state_level_routes(conn)
    raw = [(int(rid), str(name or ""), code, [int(a) for a in str(path).split(".")] if path else [])
           for rid, name, code, path in (await conn.execute(CATALOG_SQL)).all()]
    sizes: Counter[int] = Counter(a for _, _, _, chain in raw for a in chain)
    out = {}
    for rid, name, code, chain in raw:
        # The path's first id is the state root; the state is compared on its own, not as a place name.
        below = chain[1:]
        out[rid] = CatalogRoute(rid, name, code, tuple(names.get(a, "") for a in below), rid in level,
                                tuple(sizes[a] for a in below))
    return out


EXPORT_COLUMNS = ["accident_id", "hold", "r3_method", "proposal", "route_id", "route_name", "route_state",
                  "route_area", "confidence", "reason", "candidate_ids", "held_version"]


def export_rows(proposals: Sequence[Proposal], catalog: Mapping[int, CatalogRoute],
                held: Mapping[int, HeldRow]) -> list[dict[str, object]]:
    rows = []
    for p in proposals:
        c = catalog.get(p.route_id) if p.route_id is not None else None
        rows.append({"accident_id": p.accident_id, "hold": held[p.accident_id].hold,
                     "r3_method": held[p.accident_id].r3_method, "proposal": p.action, "route_id": p.route_id,
                     "route_name": c.name if c else None, "route_state": c.state_code if c else None,
                     "route_area": " > ".join(clean_area_name(a) for a in c.area_names) if c else None,
                     "confidence": p.confidence, "reason": p.reason,
                     "candidate_ids": " ".join(str(i) for i in p.candidates), "held_version": HELD_VERSION})
    return rows


def summary(proposals: Sequence[Proposal], held: Mapping[int, HeldRow]) -> dict[str, object]:
    return {
        "held": len(proposals),
        "by_proposal": dict(sorted(Counter(f"{p.action}/{p.confidence}" for p in proposals).items())),
        "by_r3_method": dict(sorted(Counter(str(held[p.accident_id].r3_method) for p in proposals).items())),
        "contradicted_rows": sum(1 for h in held.values() if h.r3_method == STATE_CONTRADICTION),
        "held_version": HELD_VERSION,
    }


async def run(conn: AsyncConnection, out: Path, overwrite: bool) -> dict[str, object]:
    held = await load_held(conn)
    catalog = await load_catalog(conn)
    proposals = propose_all(held, catalog)
    by_id = {h.accident_id: h for h in held}
    review._write(out, export_rows(proposals, catalog, by_id), EXPORT_COLUMNS, "owner_decision", overwrite=overwrite)
    return summary(proposals, by_id) | {"out": str(out)}


T = TypeVar("T")


def analyst_url(url: str | None, target_host: str | None) -> str:
    """The asyncpg URL for the analyst role, refused unless TARGET_HOST is stated (a Neon branch host,
    or `production` for the env file's own host, as runbook_helpers' _need_target) and the URL points
    at it, so a shell that forgot to retarget never reads prod by default."""
    target = (target_host or "").strip()
    if not target:
        raise SystemExit("TARGET_HOST is unset: export a Neon branch host, or TARGET_HOST=production for prod")
    if not url:
        raise SystemExit("ANALYST_DATABASE_URL is not set (the read-only analyst role's URL)")
    try:
        parsed = make_url(url)
    except ArgumentError:
        # SQLAlchemy's message quotes the whole URL, password included; never echo it.
        raise SystemExit("ANALYST_DATABASE_URL is not a valid URL") from None
    if target != "production" and (parsed.host or "").lower() != target.lower():
        raise SystemExit("ANALYST_DATABASE_URL does not point at TARGET_HOST; run through ANALYSTMOD, which retargets it")
    return parsed.set(drivername="postgresql+asyncpg", query={}).render_as_string(hide_password=False)


class _Target(BaseSettings):
    # The shell's TARGET_HOST only, never a .env file: the target is stated per run (as era5_window's
    # _ExportedKey reads the paid key).
    model_config = SettingsConfigDict(env_file=None, extra="ignore")
    TARGET_HOST: str = ""


def _engine_url() -> str:
    from app.config import settings

    return analyst_url(settings.ANALYST_DATABASE_URL, _Target().TARGET_HOST)


def analyst_engine() -> AsyncEngine:
    from app.pipelines.db import verified_connect_args

    url = _engine_url()
    return create_async_engine(url, poolclass=NullPool,
                               connect_args=verified_connect_args(url, var="ANALYST_DATABASE_URL"))


async def read_only(engine: AsyncEngine, fn: Callable[[AsyncConnection], Awaitable[T]]) -> T:
    """fn on one connection whose transaction is READ ONLY from its first statement and always rolled
    back: the analyst role is read-only too, but the tool must not depend on which role it was given."""
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SET TRANSACTION READ ONLY"))
            try:
                return await fn(conn)
            finally:
                await conn.rollback()
    finally:
        await engine.dispose()


async def _main(args: argparse.Namespace) -> None:
    result = await read_only(analyst_engine(), lambda conn: run(conn, Path(args.out), bool(args.overwrite)))
    print(json.dumps(result, sort_keys=True))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.data.repair.held_links")
    parser.add_argument("--out", required=True, help="proposal CSV under data/review/ (gitignored)")
    parser.add_argument("--overwrite", action="store_true", help="replace an existing proposal file")
    return parser


if __name__ == "__main__":
    asyncio.run(_main(build_parser().parse_args()))
