"""Rule r3o: replace the AAC points the 2026-02 script took from Google's Geocoding API with open
ones (owner ruling 2026-12-22: "If open source options EXIST then yes we should replace them. If
they dont we'll fallback to using googles"). Google's Maps Platform terms bar using its content to
train models and beside non-Google maps; GNIS (public domain), the MP catalog and OSM Nominatim
(ODbL) do not.

Which points are Google's: the script's provider was never stored, so an AAC snapshot point with at
least geocode.GOOGLE_MIN_DECIMALS decimals in either coordinate stands in for it (Google answers with 7;
hand-placed points carry 4 or fewer), unless it is exactly its snapshot route link's MP location
point: MP points carry 5 decimals, and on the pre-2a dump all 1,003 linked 5-decimal rows are
their location's point, copied from MP, never geocoded. A row qualifies only while its live point
is still that snapshot point, or one r3o itself placed.

Each qualifying row takes, in order:
1. catalog: its route link's (accident_route_links) catalog area point, when the area's state is
   the row's.
2. a confident open name match, GNIS summit then MP area, in the row's own state. "Confident":
   the name key (textsim.place_key of the folded text) of the mountain field, then the location
   field, each whole and then by its comma/slash/paren parts, equals the key of features that are
   all one place (within SAME_PLACE_KM of each other) in the row's state, and that place lies
   within CONFIDENT_KM of the Google point. The first key that gives such a match, in that order,
   wins. A key matching several separate places, or one place farther than CONFIDENT_KM, is a
   review candidate, not a match.
3. nominatim: the cached answer (nominatim.py) to the query the Google script sent; its first
   result in the row's state that is an outdoor feature (nominatim.Place.outdoor: natural, a park or
   nature reserve, a protected area, a viewpoint or hut), within CONFIDENT_KM. Anything else (a
   town, a road, a shop, a climbing gym) is a namesake risk and goes to review.
4. otherwise the Google point stays, coord_source google_fallback. Rows with any candidate from 2
   or 3 also go to the owner's review export (r3o-review-export / r3o-review-import).

Never decided again: rows with an owner decision (r3-review-*, r3o-review-*) or an agent review
(r3o-agent-review-*), and rows whose point another rule or a hand edit has moved since the snapshot.

One removed point comes back, through a reviewed import only (owner ruling 2026-12-23, accident
3618): a row R3 cleared as fallback_state_contradiction after an owner d3-state-fix corrected its
state. `r3o --apply` never writes it; it is a review row over all its open candidates, each in the
row's live (corrected) state. The Google point contradicts that state, so a keep-Google pick is
refused on any row whose history holds both the R3 clear and the state fix, whatever its live point."""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.data.repair import geocode, nominatim, review
from app.data.repair.framework import LOCATION, Change, fetch_accidents, run_step
from app.data.repair.geocode import D3_STATE_FIX_PREFIX, GNIS_ALIASES, STATE_CONTRADICTION, clean_mp_name, crag_norm, google_like
from app.data.repair.sources import source_family
from app.pipelines.area_tree import LocationRow, build_area_tree, root_state
from app.pipelines.geo import haversine_km
from app.pipelines.gnis import open_gnis, state_code
from app.pipelines.textsim import place_key
from app.pipelines.validate import ValidationReport

# Not "r3-...": geocode.snapshot_fixes treats any "r3-" location revision as R3's own and would
# put the snapshot (Google) point back on its next run.
R3O_VERSION = "r3o-v1"
R3O_REVIEW_VERSION = "r3o-review-v1"
# An agent's review (owner ruling 2026-12-22: "Have an agent review it") is recorded apart from the
# owner's, so the audit never shows an agent pick as an owner decision. Both freeze the row against r3o.
R3O_AGENT_REVIEW_VERSION = "r3o-agent-review-v1"
AGENT_PREFIXES = ("r3o-agent-review-",)
Reviewer = Literal["owner", "agent"]
REVIEWERS: dict[str, tuple[str, str, str]] = {
    # reviewer -> (rule_version, method for a pick, method for a keep-Google answer)
    "owner": (R3O_REVIEW_VERSION, "owner_open_pick", "owner_keep_google"),
    "agent": (R3O_AGENT_REVIEW_VERSION, "agent_open_pick", "agent_keep_google"),
}
OWNER_PREFIXES = ("r3-review-", "r3o-review-")
COORD_SOURCES = ("catalog", "gnis", "mp_area", "nominatim", "google_fallback")
# R3's POINT_STATE_KM. The feasibility check (2026-12-22) put the median name match 3.9 km from
# Google's point and 19% beyond 50 km, the namesake risk this bound is for.
CONFIDENT_KM = 25.0
SAME_PLACE_KM = 2.0
MIN_KEY_CHARS = 4
MAX_REVIEW_CANDIDATES = 12
_PARTS = re.compile(r"[,;/()]| - ")

Source = Literal["catalog", "gnis", "mp_area", "nominatim"]
Outcome = Literal["catalog", "gnis", "mp_area", "nominatim", "google_fallback", "review", "nominatim_pending"]
METHODS: dict[str, str] = {
    "catalog": "open_route_catalog", "gnis": "open_gnis_summit", "mp_area": "open_mp_area",
    "nominatim": "open_nominatim", "google_fallback": "google_fallback", "review": "google_fallback",
    "nominatim_pending": "google_fallback",
}
Point = tuple[float, float]


def open_key(name: str | None) -> str:
    return place_key(crag_norm(name))


@dataclass(frozen=True)
class Feature:
    source: Source
    ref: str
    name: str
    state: str
    lat: float
    lon: float


class NameIndex:
    def __init__(self, features: Iterable[tuple[str, Feature]]) -> None:
        by_key: dict[tuple[str, str], list[Feature]] = defaultdict(list)
        for key, f in features:
            if key and f not in by_key[(key, f.state)]:
                by_key[(key, f.state)].append(f)
        self._by_key = {k: sorted(v, key=lambda f: f.ref) for k, v in by_key.items()}

    def lookup(self, key: str, state: str) -> list[Feature]:
        return self._by_key.get((key, state), [])


def gnis_index(rows: Iterable[Sequence[object]]) -> NameIndex:
    """From (gnis_id, name, state_code, lat, lon) rows; the reviewed GNIS_ALIASES ride along."""
    def features() -> Iterable[tuple[str, Feature]]:
        for gid, name, st, lat, lon in rows:
            f = Feature("gnis", f"gnis:{int(str(gid))}", str(name), str(st), float(str(lat)), float(str(lon)))
            yield open_key(f.name), f
            for alias in GNIS_ALIASES.get(int(str(gid)), ()):
                yield open_key(alias), f
    return NameIndex(features())


def mp_area_index(rows: Iterable[Sequence[object]]) -> NameIndex:
    """From geocode.MP_LOCATIONS_SQL rows. Only areas with their own point under a US state, below
    the state root: an inherited point belongs to the parent, which matches under its own name."""
    rows = list(rows)
    names = {int(str(i)): str(n) for i, n, _, _, _ in rows}
    locations = [
        LocationRow(int(str(i)), None if p is None else int(str(p)),
                    None if la is None else float(str(la)), None if lo is None else float(str(lo)))
        for i, _, p, la, lo in rows
    ]
    roots = {int(str(i)): root_state(str(n)) for i, n, p, _, _ in rows if p is None}

    def features() -> Iterable[tuple[str, Feature]]:
        for area_id, node in build_area_tree(locations, roots).items():
            if (node.tree_status != "us" or node.state_code is None or node.lat is None or node.lon is None
                    or node.coord_precision != "own" or (node.depth or 0) <= 1):
                continue
            yield open_key(clean_mp_name(names[area_id])), Feature(
                "mp_area", f"mp:{area_id}", names[area_id], node.state_code, node.lat, node.lon
            )
    return NameIndex(features())


@dataclass(frozen=True)
class CatalogPoint:
    area_id: int
    state: str | None
    lat: float
    lon: float
    coord_precision: str


@dataclass(frozen=True)
class OpenRow:
    accident_id: int
    state: str | None
    raw_state: str | None
    mountain: str | None
    location: str | None
    google: Point
    catalog: CatalogPoint | None = None


@dataclass(frozen=True)
class Candidate:
    ref: str
    name: str
    state: str | None
    lat: float
    lon: float
    km: float
    note: str = ""


@dataclass(frozen=True)
class Decision:
    accident_id: int
    outcome: Outcome
    point: Point | None = None
    precision: str | None = None
    km: float | None = None
    reason: str = ""
    candidates: tuple[Candidate, ...] = ()
    query: str | None = None

    @property
    def coord_source(self) -> str:
        return "google_fallback" if self.outcome in ("review", "google_fallback", "nominatim_pending") else self.outcome


def name_keys(row: OpenRow) -> list[str]:
    texts: list[str] = []
    for value in (row.mountain, row.location):
        if value:
            texts += [value, *(p for p in _PARTS.split(value) if p.strip())]
    state_keys = {open_key(row.raw_state), open_key(row.state)}
    keys = (open_key(t) for t in texts)
    return list(dict.fromkeys(k for k in keys if len(k) >= MIN_KEY_CHARS and k not in state_keys))


def _one_place(features: Sequence[Feature]) -> bool:
    first = features[0]
    return all(haversine_km(first.lat, first.lon, f.lat, f.lon) <= SAME_PLACE_KM for f in features)


def _km(row: OpenRow, lat: float, lon: float) -> float:
    return haversine_km(row.google[0], row.google[1], lat, lon)


def name_match(row: OpenRow, indexes: Sequence[NameIndex]) -> tuple[Feature | None, float, list[Candidate]]:
    """The first confident match (see the module doc), and every feature a key reached on the way."""
    seen: dict[str, Candidate] = {}
    if row.state is None:
        return None, math.nan, []
    for key in name_keys(row):
        for index in indexes:
            hits = index.lookup(key, row.state)
            if not hits:
                continue
            for f in hits:
                seen.setdefault(f.ref, Candidate(f.ref, f.name, f.state, f.lat, f.lon, _km(row, f.lat, f.lon),
                                                 "" if len(hits) == 1 else f"{len(hits)} with this name"))
            km = _km(row, hits[0].lat, hits[0].lon)
            if _one_place(hits) and km <= CONFIDENT_KM:
                return hits[0], km, list(seen.values())
    return None, math.nan, list(seen.values())


def nominatim_match(row: OpenRow, results: Sequence[Mapping[str, Any]]) -> tuple[nominatim.Place | None, float, list[Candidate]]:
    in_state = [p for p in nominatim.places(results) if row.state is not None and p.state == row.state]
    candidates = [
        Candidate(p.ref, p.name, p.state, p.lat, p.lon, _km(row, p.lat, p.lon), f"{p.category}/{p.kind}")
        for p in in_state
    ]
    best = next((p for p in in_state if p.outdoor), None)
    if best is not None and (km := _km(row, best.lat, best.lon)) <= CONFIDENT_KM:
        return best, km, candidates
    return None, math.nan, candidates


def all_candidates(
    row: OpenRow, indexes: Sequence[NameIndex], cache: Mapping[str, Sequence[Mapping[str, Any]]] | None,
) -> tuple[Candidate, ...]:
    """Every open candidate a row has, confident or not: what an owner may pick when overruling an
    agent's review of the row."""
    _, _, found = name_match(row, indexes)
    query = nominatim.query_for(row.location, row.mountain, row.raw_state)
    if query is not None and cache is not None and query in cache:
        found += nominatim_match(row, cache[query])[2]
    ranked = sorted({c.ref: c for c in found}.values(), key=lambda c: (c.km, c.ref))
    return tuple(ranked[:MAX_REVIEW_CANDIDATES])


def decide(
    row: OpenRow, indexes: Sequence[NameIndex], cache: Mapping[str, Sequence[Mapping[str, Any]]] | None,
) -> Decision:
    """`cache` None means Nominatim is left out on purpose (--without-nominatim): a row it would
    have asked about falls through to google_fallback instead of nominatim_pending."""
    a = row.accident_id
    cat = row.catalog
    if cat is not None and row.state is not None and cat.state == row.state:
        precision = "crag" if cat.coord_precision == "own" else "area"
        return Decision(a, "catalog", (cat.lat, cat.lon), precision, _km(row, cat.lat, cat.lon), f"area {cat.area_id}")
    if row.state is None:
        return Decision(a, "google_fallback", reason="no_state")
    feature, km, candidates = name_match(row, indexes)
    if feature is not None:
        return Decision(a, feature.source, (feature.lat, feature.lon), "area", km, feature.ref)
    query = nominatim.query_for(row.location, row.mountain, row.raw_state)
    reason = "catalog_state_mismatch" if cat is not None else ""
    if query is not None and cache is not None:
        if query not in cache:
            return Decision(a, "nominatim_pending", reason=reason, candidates=tuple(candidates), query=query)
        place, km, more = nominatim_match(row, cache[query])
        if place is not None:
            return Decision(a, "nominatim", (place.lat, place.lon), "area", km, place.ref, query=query)
        candidates += more
    if candidates:
        ranked = tuple(sorted(candidates, key=lambda c: (c.km, c.ref))[:MAX_REVIEW_CANDIDATES])
        return Decision(a, "review", reason=reason or "no_confident_match", candidates=ranked, query=query)
    return Decision(a, "google_fallback", reason=reason or "no_open_match", query=query)


def changes_for(d: Decision, *, method: str | None = None) -> list[Change]:
    method = method or METHODS[d.outcome]
    out: list[Change] = []
    if d.point is not None:
        out += [
            Change(d.accident_id, LOCATION, d.point, method),
            Change(d.accident_id, "geocode_precision", d.precision, method),
            Change(d.accident_id, "geocode_method", method, method),
        ]
    out.append(Change(d.accident_id, "coord_source", d.coord_source, method))
    return out


def state_fix_cleared(live_point: Point | None, live_method: str | None, history: Sequence[tuple[str, str]]) -> bool:
    """R3 removed the point for contradicting a state the owner corrected (module doc)."""
    last_move = next((v for f, v in reversed(history) if f == LOCATION), None)
    return (
        live_point is None and live_method == STATE_CONTRADICTION
        and last_move is not None and last_move.startswith("r3-v")
        and any(f == "state" and v.startswith(D3_STATE_FIX_PREFIX) for f, v in history)
    )


def skip_reason(
    raw_point: Point, live_point: Point | None, history: Sequence[tuple[str, str]], live_method: str | None = None,
) -> str | None:
    if any(v.startswith(OWNER_PREFIXES) for _, v in history):
        return "owner_decided"
    if any(v.startswith(AGENT_PREFIXES) for _, v in history):
        return "agent_decided"
    last_move = next((v for f, v in reversed(history) if f == LOCATION), None)
    if live_point == raw_point or (last_move is not None and last_move.startswith("r3o-v")):
        return None
    if state_fix_cleared(live_point, live_method, history):
        return None
    return "point_removed" if live_point is None else "point_moved"


RAW_SQL = (
    "SELECT accident_id, source, mountain, latitude, longitude FROM internal.accidents_raw "
    "WHERE latitude IS NOT NULL AND longitude IS NOT NULL ORDER BY accident_id"
)
GNIS_SQL = "SELECT gnis_id, name, state_code, lat, lon FROM gnis_summits"
MP_LOCATIONS_SQL = "SELECT mp_id, name, parent_id, latitude, longitude FROM mp_locations"
# A route link's point is its route's area's (never mp_routes lat/lon: owner decision 2026-10-12).
CATALOG_SQL = """
SELECT l.accident_id, a.area_id, a.state_code, a.lat, a.lon, a.coord_precision
FROM accident_route_links l
LEFT JOIN canonical_routes r ON r.route_id = l.route_id
JOIN canonical_areas a ON a.area_id = coalesce(l.area_id, r.area_id)
WHERE a.lat IS NOT NULL AND a.lon IS NOT NULL
"""
# Equality within 1e-7 degrees (about 1 cm), so a float8 round trip never hides a copied point.
MP_POINT_SQL = """
SELECT r.accident_id FROM internal.accidents_raw r
JOIN mp_routes m ON m.mp_route_id = r.mp_route_id
JOIN mp_locations l ON l.mp_id = m.location_id
WHERE abs(l.latitude - r.latitude) < 1e-7 AND abs(l.longitude - r.longitude) < 1e-7
"""
HISTORY_SQL = "SELECT accident_id, field, rule_version, method FROM internal.accident_revisions ORDER BY id"


@dataclass
class Loaded:
    rows: list[OpenRow]
    skipped: Counter[str] = field(default_factory=Counter)
    indexes: tuple[NameIndex, ...] = ()
    mp_location_points: int = 0
    agent_decided: set[int] = field(default_factory=set)
    state_fix_cleared: set[int] = field(default_factory=set)
    # Any row, cleared or since re-placed: an R3 state-contradiction clear plus an owner state fix.
    state_fix_contradicted: set[int] = field(default_factory=set)


async def load(conn: AsyncConnection, *, include_agent_decided: bool = False) -> Loaded:
    """`include_agent_decided` (owner imports only) keeps the rows an agent's review froze, so the
    owner can overrule them; they are listed in `agent_decided`."""
    raw = (await conn.execute(text(RAW_SQL))).all()
    live = {
        int(str(r["accident_id"])): r
        for r in await fetch_accidents(conn, ["latitude", "longitude", "state", "location", "geocode_method"])
    }
    history: dict[int, list[tuple[str, str]]] = defaultdict(list)
    r3_contradicted: set[int] = set()
    for a, f, v, m in (await conn.execute(text(HISTORY_SQL))).all():
        history[int(a)].append((str(f), str(v)))
        if m == STATE_CONTRADICTION and str(v).startswith("r3-v"):
            r3_contradicted.add(int(a))
    catalog = {
        int(a): CatalogPoint(int(area), None if st is None else str(st), float(la), float(lo), str(prec))
        for a, area, st, la, lo, prec in (await conn.execute(text(CATALOG_SQL))).all()
    }
    gnis_rows = (await conn.execute(text(GNIS_SQL))).all()
    if not gnis_rows:
        raise SystemExit("gnis_summits is empty: run python -m app.pipelines.gnis first")
    loaded = Loaded([], Counter(), (gnis_index(gnis_rows), mp_area_index((await conn.execute(text(MP_LOCATIONS_SQL))).all())))
    loaded.state_fix_contradicted = {
        a for a in r3_contradicted if any(f == "state" and v.startswith(D3_STATE_FIX_PREFIX) for f, v in history[a])
    }
    mp_points = {int(a) for (a,) in (await conn.execute(text(MP_POINT_SQL))).all()}
    for accident_id, source, mountain, lat, lon in raw:
        a = int(accident_id)
        if source_family(source) != "aac" or not google_like(float(lat), float(lon)):
            continue
        if a in mp_points:
            loaded.mp_location_points += 1
            continue
        row = live.get(a)
        if row is None:
            loaded.skipped["not_live"] += 1
            continue
        live_lat, live_lon = row["latitude"], row["longitude"]
        live_point = None if live_lat is None or live_lon is None else (float(str(live_lat)), float(str(live_lon)))
        past = history.get(a, ())
        live_method = None if row["geocode_method"] is None else str(row["geocode_method"])
        why = skip_reason((float(lat), float(lon)), live_point, past, live_method)
        if why == "agent_decided" and include_agent_decided:
            loaded.agent_decided.add(a)
            why = None
        if why is not None:
            loaded.skipped[why] += 1
            continue
        if state_fix_cleared(live_point, live_method, past):
            loaded.state_fix_cleared.add(a)
        raw_state = None if row["state"] is None else str(row["state"])
        loaded.rows.append(OpenRow(
            a, state_code(raw_state), raw_state, None if mountain is None else str(mountain),
            None if row["location"] is None else str(row["location"]), (float(lat), float(lon)), catalog.get(a),
        ))
    return loaded


def _cache(args: argparse.Namespace) -> Mapping[str, Sequence[Mapping[str, Any]]] | None:
    if getattr(args, "without_nominatim", False):
        return None
    path = getattr(args, "nominatim_cache", None)
    return nominatim.load_cache(Path(path) if path else nominatim.CACHE_PATH)


def _bands(kms: Iterable[float]) -> dict[str, int]:
    bands: Counter[str] = Counter()
    for km in kms:
        bands["<=1km" if km <= 1 else "<=5km" if km <= 5 else "<=25km" if km <= 25 else ">25km"] += 1
    return dict(sorted(bands.items()))


async def decisions(conn: AsyncConnection, args: argparse.Namespace) -> tuple[Loaded, list[Decision]]:
    loaded = await load(conn)
    cache = _cache(args)
    return loaded, [decide(r, loaded.indexes, cache) for r in loaded.rows]


async def run_r3o(conn: AsyncConnection, args: argparse.Namespace) -> dict[str, object]:
    loaded, every = await decisions(conn, args)
    report = ValidationReport("repair:r3o")
    for a in sorted(loaded.state_fix_cleared):
        report.quarantine(str(a), "state_fix_cleared")
    decided = [d for d in every if d.accident_id not in loaded.state_fix_cleared]
    outcomes = Counter(d.outcome for d in decided)
    pending = sorted({d.query for d in decided if d.outcome == "nominatim_pending" and d.query})
    if args.apply and pending:
        raise SystemExit(
            f"{len(pending)} Nominatim queries are not cached: run r3o-queries and nominatim fetch first, "
            "or pass --without-nominatim"
        )
    changes: list[Change] = []
    for d in decided:
        if d.point is not None:
            report.accept()
        else:
            report.quarantine(str(d.accident_id), d.outcome)
        changes += changes_for(d)
    summary = await run_step(conn, step="r3o", rule_version=R3O_VERSION, changes=changes, report=report, apply=args.apply)
    by_source: dict[str, list[float]] = defaultdict(list)
    for d in decided:
        if d.km is not None:
            by_source[d.outcome].append(d.km)
    return summary | {
        "google_points": len(loaded.rows) + sum(loaded.skipped.values()),
        "mp_location_points_not_google": loaded.mp_location_points,
        "considered": len(loaded.rows),
        "skipped": dict(sorted(loaded.skipped.items())),
        "state_fix_cleared": len(loaded.state_fix_cleared),
        "outcomes": dict(sorted(outcomes.items())),
        "coord_source": dict(sorted(Counter(d.coord_source for d in decided).items())),
        "reasons": dict(sorted(Counter(d.reason for d in decided if d.point is None).items())),
        "distance_from_google": {k: _bands(v) for k, v in sorted(by_source.items())},
        "nominatim_pending_queries": len(pending),
        "nominatim_estimated_seconds": round(len(pending) * nominatim.MIN_INTERVAL_S),
    }


async def run_r3o_queries(conn: AsyncConnection, args: argparse.Namespace) -> dict[str, object]:
    """Writes the uncached Nominatim queries r3o would ask (place text and state only) for
    `python -m app.data.repair.nominatim fetch`. Read-only on the database."""
    _, decided = await decisions(conn, argparse.Namespace(without_nominatim=False, nominatim_cache=getattr(args, "nominatim_cache", None)))
    queries = sorted({d.query for d in decided if d.outcome == "nominatim_pending" and d.query})
    out = Path(args.out) if args.out else nominatim.QUERIES_PATH
    if not out.resolve().is_relative_to(nominatim.CACHE_DIR.resolve()):
        raise ValueError(f"query lists go under {nominatim.CACHE_DIR} (gitignored), not {out}")
    if out.exists() and not args.overwrite:
        raise FileExistsError(f"{out.name} already exists; pass --overwrite to replace it")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(queries, indent=1), encoding="utf-8")
    return {"queries": len(queries), "path": str(out), "estimated_seconds": round(len(queries) * nominatim.MIN_INTERVAL_S)}


REVIEW_COLUMNS = ["accident_id", "source_id", "state", "mountain", "location", "google_lat", "google_lon", "reason", "candidates", "reviewer"]
KEEP_GOOGLE = "google_fallback"


def _token(c: Candidate) -> str:
    return c.ref.lower()


async def _review_pool(
    conn: AsyncConnection, args: argparse.Namespace, *, owner: bool = False,
) -> tuple[dict[int, OpenRow], dict[int, Decision], list[Decision], Loaded]:
    """Rows pending review, every decision, and the loaded rows. The agent-reviewed rows the owner
    may overrule (owner only) and the state-fix cleared rows are reviews over all of their open
    candidates."""
    loaded = await load(conn, include_agent_decided=owner)
    cache = _cache(args)
    decided = [decide(r, loaded.indexes, cache) for r in loaded.rows]
    # Cleared and agent-reviewed rows take their candidates from all_candidates, which uses only
    # cached answers, so their queries (a cleared row's is new: it names the corrected state) never
    # block a review.
    from_all = loaded.state_fix_cleared | loaded.agent_decided
    if any(d.outcome == "nominatim_pending" and d.accident_id not in from_all for d in decided):
        raise SystemExit("Nominatim queries are not cached yet: fetch them first, or pass --without-nominatim")
    rows = {r.accident_id: r for r in loaded.rows}
    pool = {d.accident_id: d for d in decided if d.outcome == "review" and d.accident_id not in loaded.agent_decided}
    for a in loaded.state_fix_cleared:
        pool[a] = Decision(a, "review", reason="state_fix_cleared", candidates=all_candidates(rows[a], loaded.indexes, cache))
    for a in loaded.agent_decided:
        pool[a] = Decision(a, "review", reason="agent_decided", candidates=all_candidates(rows[a], loaded.indexes, cache))
    return rows, pool, [d for d in decided if d.accident_id not in loaded.agent_decided], loaded


async def run_r3o_review_export(conn: AsyncConnection, args: argparse.Namespace) -> dict[str, object]:
    """Place text, state, the Google point and the candidates only: never the narrative or anyone's name."""
    rows, pool, _, _ = await _review_pool(conn, args)
    source_ids = {
        int(str(r["accident_id"])): r["source_id"] for r in await fetch_accidents(conn, ["source_id"])
    }
    out_rows = []
    for a, d in sorted(pool.items()):
        r = rows[a]
        listed = "; ".join(
            f"{_token(c)} | {c.name} | {c.state} | {c.lat:.5f},{c.lon:.5f} | {c.km:.1f} km" + (f" | {c.note}" if c.note else "")
            for c in d.candidates
        )
        out_rows.append({
            "accident_id": a, "source_id": source_ids.get(a), "state": r.raw_state, "mountain": r.mountain,
            "location": r.location, "google_lat": r.google[0], "google_lon": r.google[1], "reason": d.reason,
            "candidates": listed, "reviewer": "",
        })
    out = Path(args.out) if args.out else review.REVIEW_DIR / "r3o_review.csv"
    review._write(out, out_rows, REVIEW_COLUMNS, "pick", overwrite=args.overwrite)
    return {
        "exported": len(out_rows), "path": str(out),
        "instructions": (
            "pick = the candidate token (gnis:…, mp:…, osm:…) that is the place the record names, "
            f"or {KEEP_GOOGLE} to keep the Google point labelled; reviewer = owner (or agent) on every row; "
            "delete rows you did not decide"
        ),
    }


def owner_pick_changes(d: Decision, pick: str, reviewer: Reviewer = "owner") -> list[Change]:
    _, pick_method, keep_method = REVIEWERS[reviewer]
    if pick == KEEP_GOOGLE:
        return changes_for(Decision(d.accident_id, "google_fallback"), method=keep_method)
    chosen = [c for c in d.candidates if _token(c) == pick]
    if not chosen:
        raise ValueError(f"accident {d.accident_id}: {pick!r} is not one of its candidates")
    c = chosen[0]
    source: Outcome = "gnis" if pick.startswith("gnis:") else "mp_area" if pick.startswith("mp:") else "nominatim"
    return changes_for(Decision(d.accident_id, source, (c.lat, c.lon), "area", c.km), method=pick_method)


# An agent's points file names each point's source in its own words; these are the words that
# agree with the pick token's prefix.
POINT_SOURCES: dict[str, frozenset[str]] = {
    "gnis": frozenset({"gnis", "gnis_domesticnames"}),
    "mp": frozenset({"mp", "mp_area"}),
    "osm": frozenset({"osm", "nominatim"}),
}


def load_agent_points(path: Path) -> tuple[dict[int, Candidate], frozenset[int]]:
    """An agent's points file (accident_id, pick, source, open_name, open_lat, open_lon, reviewer):
    the open points it found for rows r3o left at google_fallback, which carry no candidates of
    their own, and every id the file covers. Rows picking google_fallback carry no point. Every row
    must say reviewer=agent."""
    points: dict[int, Candidate] = {}
    ids: set[int] = set()
    with path.open(newline="", encoding="utf-8-sig") as fh:
        for number, row in enumerate(csv.DictReader(fh), start=1):
            where = f"{path.name} row {number}"
            if (row.get("reviewer") or "").strip().lower() != "agent":
                raise ValueError(f"{where}: a points file is an agent's review (reviewer=agent)")
            raw_id = (row.get("accident_id") or "").strip()
            if not raw_id.isdecimal() or int(raw_id) in ids:
                raise ValueError(f"{where}: invalid or duplicate accident_id {raw_id!r}")
            ids.add(int(raw_id))
            pick = (row.get("pick") or "").strip().lower()
            if pick in ("", KEEP_GOOGLE):
                continue
            prefix = pick.split(":", 1)[0]
            if prefix not in POINT_SOURCES or (row.get("source") or "").strip().lower() not in POINT_SOURCES[prefix]:
                raise ValueError(f"{where}: pick {pick!r} with source {row.get('source')!r} is not gnis, mp or osm")
            try:
                lat, lon = float(row.get("open_lat") or ""), float(row.get("open_lon") or "")
            except ValueError:
                raise ValueError(f"{where}: open_lat/open_lon are not numbers") from None
            if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError(f"{where}: point ({lat}, {lon}) out of range")
            points[int(raw_id)] = Candidate(pick, (row.get("open_name") or "").strip(), None, lat, lon, math.nan)
    return points, frozenset(ids)


def file_reviewer(path: Path, declared: str | None) -> Reviewer:
    """--reviewer is required, and so is the file's own `reviewer` column, filled with that same
    reviewer on every row: an agent's file can never be imported as the owner's, nor a file that
    does not say who decided it."""
    if declared not in REVIEWERS:
        raise ValueError("r3o-review-import needs --reviewer owner or --reviewer agent")
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        if "reviewer" not in (reader.fieldnames or []):
            raise ValueError(f"{path.name} has no reviewer column (owner or agent on every row)")
        named = {(r.get("reviewer") or "").strip().lower() for r in reader}
    if named and named != {declared}:
        raise ValueError(f"{path.name} says reviewer {sorted(named)}, not {declared!r}")
    return "agent" if declared == "agent" else "owner"


# A points file's coordinates are copied from its source, so they must match the source's own
# point this closely; GNIS and MP carry 5-7 decimals, a metre or so.
POINT_MATCH_KM = 0.1


@dataclass(frozen=True)
class SourcePoint:
    state: str | None
    lat: float
    lon: float


def gnis_points(lines: Iterable[str], wanted: Iterable[int]) -> dict[int, SourcePoint]:
    """Every GNIS feature (any class, not only summits) whose id is in `wanted`, from the
    DomesticNames national file."""
    want = set(wanted)
    out: dict[int, SourcePoint] = {}
    reader = csv.DictReader((line.rstrip("\r\n") for line in lines), delimiter="|", quoting=csv.QUOTE_NONE)
    for row in reader:
        ref = (row.get("feature_id") or "").strip()
        if not ref.isdecimal() or int(ref) not in want:
            continue
        try:
            out[int(ref)] = SourcePoint(state_code(row.get("state_name")), float(row["prim_lat_dec"]), float(row["prim_long_dec"]))
        except (TypeError, ValueError):
            continue
    return out


def mp_points(rows: Iterable[Sequence[object]]) -> dict[int, SourcePoint]:
    """Every MP area with a point (its own or inherited), with its state; from MP_LOCATIONS_SQL rows."""
    rows = list(rows)
    locations = [
        LocationRow(int(str(i)), None if p is None else int(str(p)),
                    None if la is None else float(str(la)), None if lo is None else float(str(lo)))
        for i, _, p, la, lo in rows
    ]
    roots = {int(str(i)): root_state(str(n)) for i, n, p, _, _ in rows if p is None}
    return {
        area_id: SourcePoint(node.state_code, node.lat, node.lon)
        for area_id, node in build_area_tree(locations, roots).items()
        if node.lat is not None and node.lon is not None
    }


def osm_points(cache: Mapping[str, Sequence[Mapping[str, Any]]] | None) -> dict[str, SourcePoint]:
    if not cache:
        return {}
    return {p.ref: SourcePoint(p.state, p.lat, p.lon) for results in cache.values() for p in nominatim.places(results)}


def record_states(row_states: Mapping[int, str | None], state_file: Path | None) -> dict[int, str]:
    """The record's state, else the state the no-state research proposed for it (proposed_state)."""
    proposed: dict[int, str] = {}
    if state_file is not None:
        with state_file.open(newline="", encoding="utf-8-sig") as fh:
            for r in csv.DictReader(fh):
                code = state_code(r.get("proposed_state"))
                if (r.get("accident_id") or "").strip().isdecimal() and code:
                    proposed[int(r["accident_id"])] = code
    out = {a: s for a, s in row_states.items() if s}
    return {**proposed, **out}


def check_agent_point(
    c: Candidate, state: str | None, *, gnis: Mapping[int, SourcePoint], mp: Mapping[int, SourcePoint],
    osm: Mapping[str, SourcePoint], nearby_states: frozenset[str] | None,
) -> str | None:
    """Why an agent's point is refused, or None. The point must be its source's own point (the ref
    exists, the coordinates agree within POINT_MATCH_KM) and lie in the record's state. Distance from
    the Google point is not checked: many Google points are hundreds of km wrong.
    An OSM ref outside the Nominatim cache cannot be looked up; its state then comes from the GNIS
    summits within geocode.POINT_STATE_KM of it (`nearby_states`), R3's test for a point's state."""
    if state is None:
        return "no_state"
    prefix, _, ident = c.ref.partition(":")
    source: SourcePoint | None
    if prefix == "gnis":
        source = gnis.get(int(ident)) if ident.isdecimal() else None
    elif prefix == "mp":
        source = mp.get(int(ident)) if ident.isdecimal() else None
    else:
        source = osm.get(c.ref)
        if source is None:
            if not nearby_states:
                return "osm_unverified_state_unknown"
            return None if state in nearby_states else "outside_state"
    if source is None:
        return "ref_not_found"
    if haversine_km(source.lat, source.lon, c.lat, c.lon) > POINT_MATCH_KM:
        return "coords_differ_from_source"
    if source.state != state:
        return "outside_state"
    return None


async def verify_agent_points(
    conn: AsyncConnection, points: Mapping[int, Candidate], states: Mapping[int, str],
    gnis_file: Path | None, cache: Mapping[str, Sequence[Mapping[str, Any]]] | None,
) -> dict[int, str]:
    """accident_id -> refusal reason, for every agent point that fails check_agent_point."""
    gnis_ids = [int(c.ref[5:]) for c in points.values() if c.ref.startswith("gnis:")]
    if gnis_ids and gnis_file is None:
        raise ValueError("gnis: picks in a points file need --gnis-file (the GNIS DomesticNames national file)")
    gnis = gnis_points(open_gnis(gnis_file), gnis_ids) if gnis_ids and gnis_file is not None else {}
    mp = mp_points((await conn.execute(text(MP_LOCATIONS_SQL))).all())
    osm = osm_points(cache)
    unverified = {a: c for a, c in points.items() if c.ref.startswith("osm:") and c.ref not in osm}
    nearby: dict[int, frozenset[str]] = {}
    if unverified:
        found = geocode.point_states([(c.lat, c.lon) for c in unverified.values()], await geocode._index(conn))
        nearby = {a: found[(c.lat, c.lon)].states for a, c in unverified.items() if (c.lat, c.lon) in found}
    refused: dict[int, str] = {}
    for a, c in points.items():
        why = check_agent_point(c, states.get(a), gnis=gnis, mp=mp, osm=osm, nearby_states=nearby.get(a))
        if why is not None:
            refused[a] = why
    return refused


AGENT_REVERT_FIELDS = ("geocode_precision", "geocode_method")


async def _agent_old_values(conn: AsyncConnection, ids: Sequence[int]) -> dict[int, dict[str, str | None]]:
    """The values an agent's review replaced, per row: what an owner keep-Google answer restores."""
    out: dict[int, dict[str, str | None]] = defaultdict(dict)
    result = await conn.execute(
        text(
            "SELECT accident_id, field, old_value FROM internal.accident_revisions "
            "WHERE rule_version = :rv AND field = ANY(CAST(:f AS text[])) AND accident_id = ANY(CAST(:ids AS integer[]))"
        ),
        {"rv": R3O_AGENT_REVIEW_VERSION, "f": list(AGENT_REVERT_FIELDS), "ids": list(ids)},
    )
    for a, f, old in result.all():
        out[int(a)][str(f)] = None if old is None else str(old)
    return out


def owner_keep_over_agent(
    accident_id: int, google: Point, old: Mapping[str, str | None],
) -> list[Change]:
    """An owner's keep-Google answer on a row an agent moved: the Google (snapshot) point comes
    back with the precision and method the agent's review replaced. The agent's revisions stay."""
    _, _, keep_method = REVIEWERS["owner"]
    out = [Change(accident_id, LOCATION, google, keep_method)]
    out += [Change(accident_id, f, old[f], keep_method) for f in AGENT_REVERT_FIELDS if f in old]
    out.append(Change(accident_id, "coord_source", KEEP_GOOGLE, keep_method))
    return out


async def run_r3o_review_import(conn: AsyncConnection, args: argparse.Namespace) -> dict[str, object]:
    reviewer = file_reviewer(Path(args.review_file), getattr(args, "reviewer", None))
    rule_version, _, keep_method = REVIEWERS[reviewer]
    rows, pool, decided, loaded = await _review_pool(conn, args, owner=reviewer == "owner")
    cleared = loaded.state_fix_cleared
    refused: dict[int, str] = {}
    points_file = getattr(args, "points_file", None)
    if points_file:
        if reviewer != "agent":
            raise ValueError("--points-file is for an agent's review only (--reviewer agent)")
        # The rows r3o left at google_fallback have no candidates to pick from; the agent's own
        # point becomes the row's one candidate, so the pick checks below apply unchanged. A
        # state-fix cleared row is always a review row: the agent's point joins its candidates.
        points, covered = load_agent_points(Path(points_file))
        fallback = {
            d.accident_id: pool.get(d.accident_id, d) for d in decided
            if d.accident_id in covered and (d.outcome == "google_fallback" or d.accident_id in cleared)
        }
        state_file = getattr(args, "state_file", None)
        states = record_states({a: rows[a].state for a in fallback}, Path(state_file) if state_file else None)
        gnis_file = getattr(args, "gnis_file", None)
        mine = {a: points[a] for a in fallback if a in points}
        refused = await verify_agent_points(conn, mine, states, Path(gnis_file) if gnis_file else None, _cache(args))
        for a, d in fallback.items():
            c = points.get(a)
            extra = () if c is None else (replace(c, km=_km(rows[a], c.lat, c.lon)),)
            pool[a] = replace(d, candidates=d.candidates + extra)
    allowed = frozenset({KEEP_GOOGLE} | {_token(c) for d in pool.values() for c in d.candidates})
    picks = review.read_decisions(Path(args.review_file), key="accident_id", decision_column="pick", allowed=allowed)
    stray = sorted(set(picks) - set(pool))
    if stray:
        raise ValueError(f"{len(stray)} accident id(s) not pending r3o review, e.g. {stray[:5]}")
    no_keep = cleared | loaded.state_fix_contradicted
    no_google = sorted(a for a, p in picks.items() if p == KEEP_GOOGLE and a in no_keep)
    if no_google:
        raise ValueError(f"accident(s) {no_google[:5]}: R3 cleared the Google point for contradicting the owner-corrected "
                         "state, so it cannot be kept; pick an open point or leave the row out")
    # A refused point is reported, not imported: its row stays as r3o left it.
    picks = {a: p for a, p in picks.items() if a not in refused or p == KEEP_GOOGLE}
    overruled = sorted(a for a in picks if pool[a].reason == "agent_decided")
    old_values = await _agent_old_values(conn, overruled) if overruled else {}
    report = ValidationReport("repair:r3o-review")
    changes: list[Change] = []
    for a, pick in sorted(picks.items()):
        if pick == KEEP_GOOGLE:
            report.quarantine(str(a), KEEP_GOOGLE)
        else:
            report.accept()
        if pick == KEEP_GOOGLE and a in overruled:
            changes += owner_keep_over_agent(a, rows[a].google, old_values.get(a, {}))
        else:
            changes += owner_pick_changes(pool[a], pick, reviewer)
    summary = await run_step(
        conn, step="r3o-review", rule_version=rule_version, changes=changes, report=report, apply=args.apply
    )
    kept = sorted(a for a, pick in picks.items() if pick == KEEP_GOOGLE)
    if args.apply and kept:
        # A keep answer usually changes nothing (r3o already wrote google_fallback), and the writer
        # records only changes; without this row the answer would not freeze the row against r3o.
        await conn.execute(
            text(
                "INSERT INTO internal.accident_revisions (accident_id, field, old_value, new_value, method, rule_version, run_id) "
                "SELECT a, 'coord_source', :v, :v, :method, :rv, CAST(:run AS uuid) "
                "FROM unnest(CAST(:ids AS integer[])) AS a ON CONFLICT ON CONSTRAINT accident_revisions_key DO NOTHING"
            ),
            {"v": KEEP_GOOGLE, "method": keep_method, "rv": rule_version, "run": summary["run_id"], "ids": kept},
        )
    return summary | {
        "kept_google": len(kept), "reviewer": reviewer, "overruled_agent": len(overruled),
        "refused": dict(sorted(Counter(refused.values()).items())),
        "refused_rows": {str(a): why for a, why in sorted(refused.items())},
    }
