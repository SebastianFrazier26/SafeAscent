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
(r3o-agent-review-*), and rows whose point another rule or a hand edit has moved since the snapshot."""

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

from app.data.repair import nominatim, review
from app.data.repair.framework import LOCATION, Change, fetch_accidents, run_step
from app.data.repair.geocode import GNIS_ALIASES, clean_mp_name, crag_norm, google_like
from app.data.repair.sources import source_family
from app.pipelines.area_tree import LocationRow, build_area_tree, root_state
from app.pipelines.geo import haversine_km
from app.pipelines.gnis import state_code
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


def skip_reason(
    raw_point: Point, live_point: Point | None, history: Sequence[tuple[str, str]],
) -> str | None:
    if any(v.startswith(OWNER_PREFIXES) for _, v in history):
        return "owner_decided"
    if any(v.startswith(AGENT_PREFIXES) for _, v in history):
        return "agent_decided"
    last_move = next((v for f, v in reversed(history) if f == LOCATION), None)
    if live_point == raw_point or (last_move is not None and last_move.startswith("r3o-v")):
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
HISTORY_SQL = "SELECT accident_id, field, rule_version FROM internal.accident_revisions ORDER BY id"


@dataclass
class Loaded:
    rows: list[OpenRow]
    skipped: Counter[str] = field(default_factory=Counter)
    indexes: tuple[NameIndex, ...] = ()
    mp_location_points: int = 0


async def load(conn: AsyncConnection) -> Loaded:
    raw = (await conn.execute(text(RAW_SQL))).all()
    live = {
        int(str(r["accident_id"])): r
        for r in await fetch_accidents(conn, ["latitude", "longitude", "state", "location"])
    }
    history: dict[int, list[tuple[str, str]]] = defaultdict(list)
    for a, f, v in (await conn.execute(text(HISTORY_SQL))).all():
        history[int(a)].append((str(f), str(v)))
    catalog = {
        int(a): CatalogPoint(int(area), None if st is None else str(st), float(la), float(lo), str(prec))
        for a, area, st, la, lo, prec in (await conn.execute(text(CATALOG_SQL))).all()
    }
    gnis_rows = (await conn.execute(text(GNIS_SQL))).all()
    if not gnis_rows:
        raise SystemExit("gnis_summits is empty: run python -m app.pipelines.gnis first")
    loaded = Loaded([], Counter(), (gnis_index(gnis_rows), mp_area_index((await conn.execute(text(MP_LOCATIONS_SQL))).all())))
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
        why = skip_reason((float(lat), float(lon)), live_point, history.get(a, ()))
        if why is not None:
            loaded.skipped[why] += 1
            continue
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
    loaded, decided = await decisions(conn, args)
    outcomes = Counter(d.outcome for d in decided)
    pending = sorted({d.query for d in decided if d.outcome == "nominatim_pending" and d.query})
    if args.apply and pending:
        raise SystemExit(
            f"{len(pending)} Nominatim queries are not cached: run r3o-queries and nominatim fetch first, "
            "or pass --without-nominatim"
        )
    report = ValidationReport("repair:r3o")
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


REVIEW_COLUMNS = ["accident_id", "source_id", "state", "mountain", "location", "google_lat", "google_lon", "reason", "candidates"]
KEEP_GOOGLE = "google_fallback"


def _token(c: Candidate) -> str:
    return c.ref.lower()


async def _review_pool(conn: AsyncConnection, args: argparse.Namespace) -> tuple[dict[int, OpenRow], dict[int, Decision]]:
    loaded, decided = await decisions(conn, args)
    if any(d.outcome == "nominatim_pending" for d in decided):
        raise SystemExit("Nominatim queries are not cached yet: fetch them first, or pass --without-nominatim")
    rows = {r.accident_id: r for r in loaded.rows}
    return rows, {d.accident_id: d for d in decided if d.outcome == "review"}


async def run_r3o_review_export(conn: AsyncConnection, args: argparse.Namespace) -> dict[str, object]:
    """Place text, state, the Google point and the candidates only: never the narrative or anyone's name."""
    rows, pool = await _review_pool(conn, args)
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
            "candidates": listed,
        })
    out = Path(args.out) if args.out else review.REVIEW_DIR / "r3o_review.csv"
    review._write(out, out_rows, REVIEW_COLUMNS, "pick", overwrite=args.overwrite)
    return {
        "exported": len(out_rows), "path": str(out),
        "instructions": (
            "pick = the candidate token (gnis:…, mp:…, osm:…) that is the place the record names, "
            f"or {KEEP_GOOGLE} to keep the Google point labelled; delete rows you did not decide"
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
    """--reviewer is required, and a file's own `reviewer` column (an agent's picks carry one) must
    agree on every row: an agent's file can never be imported as the owner's."""
    if declared not in REVIEWERS:
        raise ValueError("r3o-review-import needs --reviewer owner or --reviewer agent")
    with path.open(newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    named = {(r.get("reviewer") or "").strip().lower() for r in rows if "reviewer" in r}
    if named and named != {declared}:
        raise ValueError(f"{path.name} says reviewer {sorted(named)}, not {declared!r}")
    return "agent" if declared == "agent" else "owner"


async def run_r3o_review_import(conn: AsyncConnection, args: argparse.Namespace) -> dict[str, object]:
    reviewer = file_reviewer(Path(args.review_file), getattr(args, "reviewer", None))
    rule_version, _, keep_method = REVIEWERS[reviewer]
    rows, pool = await _review_pool(conn, args)
    points_file = getattr(args, "points_file", None)
    if points_file:
        if reviewer != "agent":
            raise ValueError("--points-file is for an agent's review only (--reviewer agent)")
        # The rows r3o left at google_fallback have no candidates to pick from; the agent's own
        # point becomes the row's one candidate, so the pick checks below apply unchanged.
        points, covered = load_agent_points(Path(points_file))
        _, decided = await decisions(conn, args)
        for d in decided:
            if d.outcome != "google_fallback" or d.accident_id not in covered:
                continue
            c = points.get(d.accident_id)
            extra = () if c is None else (replace(c, km=_km(rows[d.accident_id], c.lat, c.lon)),)
            pool[d.accident_id] = replace(d, candidates=extra)
    allowed = frozenset({KEEP_GOOGLE} | {_token(c) for d in pool.values() for c in d.candidates})
    picks = review.read_decisions(Path(args.review_file), key="accident_id", decision_column="pick", allowed=allowed)
    stray = sorted(set(picks) - set(pool))
    if stray:
        raise ValueError(f"{len(stray)} accident id(s) not pending r3o review, e.g. {stray[:5]}")
    report = ValidationReport("repair:r3o-review")
    changes: list[Change] = []
    for a, pick in sorted(picks.items()):
        if pick == KEEP_GOOGLE:
            report.quarantine(str(a), KEEP_GOOGLE)
        else:
            report.accept()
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
    return summary | {"kept_google": len(kept), "reviewer": reviewer}
