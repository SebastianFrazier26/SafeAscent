"""D3 held-link proposals, rule d3-held-v2 (owner answers on the D3 links page, 2026-12-21).

v1 (`held_links`) linked only on an exact name + state + small-area match and otherwise proposed
"leave unlinked". The owner rejected every sampled leave-unlinked card whose record names a route:
"look by route name then match areas by closeness". v2 therefore:

1. Searches the route list by the record's route name (loosened: filler words, plurals, spacing,
   one-letter typos, a name inside a longer distinctive name; never a variant such as "West Face"
   for "West Buttress"), then picks among same-named routes by closeness to the record's own place:
   filed under an area the record names, or within a few km of it, in the record's state.
2. When the route is not in the list at a usable place (filed directly under a state, outside the
   US, or missing), proposes `add_route`: a reviewed supplemental route to be researched and added.
3. No route named: leaves the route empty but keeps the accident's area.

Proposal only, like v1: the CLI runs as the read-only `analyst` role in a READ ONLY transaction
that is rolled back, and writes only gitignored review CSVs. Run from backend/ with the runbook
helpers sourced and TARGET_HOST set to a Neon branch host:
    TARGET_HOST=<branch host> ANALYSTMOD app.data.repair.held_links_v2 --out ../data/review/<name>.csv \
        [--state-file ../data/review/<backfill>.csv] [--kept-out ../data/review/<name>.csv]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.data.repair import review
from app.data.repair.geocode import _state_level_routes, foreign_state
from app.data.repair.held_links import (
    HIGH, LEAVE, LINK, LOW, HeldRow, analyst_engine, clean_area_name, generic_name, load_held, place_text,
    read_only,
)
from app.data.repair.legacy_links import _legacy_id, _legacy_rows
from app.catalog_ids import SUPPLEMENTAL_ID_FLOOR
from app.pipelines.geo import haversine_km
from app.pipelines.gnis import state_code
from app.pipelines.supplemental_catalog import SuppRoute
from app.pipelines.textsim import normalize_text, place_key

HELD_VERSION = "d3-held-v2"
ADD = "add_route"
DEFERRED = "deferred_foreign"
# A place that holds more routes than this (Yosemite Valley, a national park) narrows a name too
# little: a route under it but under no smaller named place is only a low-confidence link.
BROAD_AREA_ROUTES = 500
# Distinctive names may sit a canyon away from the area the record names (Angel Falls is filed
# under neither "Kyle Canyon" nor its route); a common name must sit under the named place.
NEAR_KM = 10.0
FAR_KM = 15.0
MIN_LOOSE_CHARS = 8

_GENERIC_WORDS = frozenset({
    "north", "south", "east", "west", "northeast", "northwest", "southeast", "southwest", "ne", "nw", "se", "sw",
    "face", "ridge", "buttress", "couloir", "gully", "arete", "rib", "standard", "normal", "unnamed", "direct",
    "chimney", "crack", "dihedral", "corner", "left", "right", "center", "central", "upper", "lower", "main",
    "wall", "pillar", "slab", "spire", "tower", "summit", "route", "regular", "ordinary", "classic", "original",
})
# Extra words that make a different line, not a longer name for the same one: "West Face of the
# Exum Ridge" is not "Exum Ridge", "Standard Direct finish" is not "Standard Direct".
_VARIANT_WORDS = _GENERIC_WORDS | frozenset({
    "finish", "start", "variation", "variant", "var", "pitch", "p1", "p2", "p3", "traverse", "descent",
    "approach", "exit", "entry", "of", "to", "and", "original", "new", "old", "little", "big", "lower", "upper",
})
_ROUTE_FILLER = frozenset({"route", "the", "via", "a", "climb"})
_UNNAMED = frozenset({"", "unnamed", "unknown", "none", "na", "n a", "unnamed route", "unknown route", "various"})
_APOSTROPHE = re.compile(r"[’'`]")
_PAREN = re.compile(r"\(([^)]*)\)")
_ENUM = re.compile(r"^\s*(?:[A-Za-z]|\d{1,3})\.\s+")
_STARS = re.compile(r"^[\s*\-]+")
_AKA = re.compile(r"^\s*(?:aka|a\.k\.a\.?|formerly|also)\s+", re.I)
_PLACE_ALIASES = {"mckinley": "denali", "shawangunk": "gunk"}
# geocode.foreign_state returns ISO codes, and "CA" reads as California in a reason.
_COUNTRIES = {"CA": "Canada", "MX": "Mexico"}
_AREA_SUFFIX = frozenset({"area", "region", "proper", "crag", "cliff", "climbing", "state", "park",
                          "wilderness", "preserve", "nra", "recreation"})

# Owner answers on the D3 links page that name a route the record's text does not (2026-12-21).
# Applied to that record only; the mismatch is reported, never generalised.
OWNER_ROUTE_HINTS: dict[int, tuple[str, str]] = {
    2376: ("Keyhole Route", "owner 2026-12-21 (card c2376): 'Keyhole on longs'; the record's route text says Diamond"),
}
# Low-confidence links the owner accepted as proposed on the second links page (2026-12-21).
OWNER_ACCEPTED_LINKS: dict[int, str] = {
    3082: "owner 2026-12-21 (card u3082): 'link the first one'",
    3888: "owner 2026-12-21 (card u3888): the Original Route of the Rainbow Wall is in Juniper Canyon",
}
# Owner answers on the third links page (2026-12-21, d3_owner_items): these records keep a place and no
# route. A str names the area, matched by name in the record's state (exactly one must match); an int is a
# supplemental area; None keeps the record's own best place, if any. chk-sr073 and res-4747 share one target,
# the added Grand Teton peak area.
OWNER_PLACE_ONLY: dict[int, tuple[str | int | None, str]] = {
    4324: ("Ragged Mountain", "chk-sr018: drop 'Diagonal', keep the crag"),
    4376: ("Ragged Mountain", "chk-sr018: drop 'Diagonal', keep the crag"),
    3563: ("Henley, Forgotten Wall", "chk-sr033: drop 'Blackbeard', keep the crag"),
    4086: ("Sunset Rock", "chk-sr049: drop 'Friday the 13th', keep Sunset Rock"),
    2963: ("Thatchtop Mountain", "chk-sr080: drop 'Snake Route', keep Thatchtop"),
    2461: ("Central Buttress", "chk-sr035: an area (Central Buttress), no route"),
    3838: ("Condor Crags", "chk-sr039: Condor Crag, no route name"),
    2649: ("Toto", "chk-sr105: an area (Toto), no route"),
    2278: (8100000004, "chk-sr073: the Grand Teton, no route"),
    4747: (8100000004, "res-4747: one entry for the whole Grand Teton"),
    2818: (None, "res-2818: no route"),
}
# The owner's answers on the kept-links page (2026-12-21), by accident: "pass" applies the pass's pick,
# whose name the applied row must still carry (the page showed it), "keep" leaves the current link.
# "28 use the pass's pick"; keep k2777, k2783, k4574; k2396 "same as k3747" (both the Prow on
# Washington Column); k3220 keeps its link like k4574 (third page, kept-3220).
OWNER_KEPT_ANSWERS: dict[int, tuple[str, str | None]] = {
    2396: ("pass", "Prow, The"), 2459: ("pass", "Southwest Couloir"), 2517: ("pass", "South Side (Hogsback)"),
    2533: ("pass", "Southwest Couloir"), 2777: ("keep", None), 2783: ("keep", None), 2854: ("pass", "Jamcrack"),
    2896: ("pass", "East Ridge"), 2991: ("pass", "North Chimney"), 3057: ("pass", "Cave Route, The"),
    3220: ("keep", None), 3314: ("pass", "North Chimney"), 3317: ("pass", "Cave Route, The"),
    3404: ("pass", "East Chimney"), 3491: ("pass", "Jamcrack"), 3647: ("pass", "honey comb haulbags"),
    3747: ("pass", "Prow, The"), 3760: ("pass", "Dark Star"), 3764: ("pass", "North Ridge"),
    3842: ("pass", "Little John, Left"), 3868: ("pass", "Standard Route"), 4158: ("pass", "East Buttress"),
    4224: ("pass", "North Chimney"), 4275: ("pass", "Childs Play"), 4316: ("pass", "The Trough"),
    4336: ("pass", "North Arete"), 4505: ("pass", "Little John, Right"), 4574: ("keep", None),
    4720: ("pass", "East Face"), 4721: ("pass", "East Face"), 4749: ("pass", "East Ridge"),
    4907: ("pass", "Bongo Fury AKA FZMB"),
}


def _stem(token: str) -> str:
    return token[:-1] if len(token) > 3 and token.endswith("s") and not token.endswith("ss") else token


def route_tokens(name: str | None) -> tuple[str, ...]:
    tokens = normalize_text(_APOSTROPHE.sub("", name or "")).split()
    kept = [t for t in tokens if t not in _ROUTE_FILLER] or tokens
    return tuple(_stem(t) for t in kept)


def route_key(name: str | None) -> str:
    return " ".join(route_tokens(name))


def _squash(tokens: Sequence[str]) -> str:
    return "".join(tokens)


def _one_edit(a: str, b: str) -> bool:
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [(x, y) for x, y in zip(a, b) if x != y]
        # "Fren2y" is a typo of "Frenzy"; "Pillar 1" and "Pillar 2" are two routes.
        return len(diff) == 1 and not (diff[0][0].isdigit() and diff[0][1].isdigit())
    short, long_ = sorted((a, b), key=len)
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


def name_relation(record: Sequence[str], route: Sequence[str]) -> str | None:
    """'exact' or 'loose' when the catalog name is the record's route, else None."""
    if not record or not route:
        return None
    rs, cs = _squash(record), _squash(route)
    if rs == cs:
        return "exact"
    if len(rs) < MIN_LOOSE_CHARS or all(t in _GENERIC_WORDS for t in record):
        return None
    if _one_edit(rs, cs):
        return "loose"
    # The record's name, spaced or not, as whole catalog tokens plus at most two distinctive extras
    # ("Hosemonster" = "Vegas Hose Monster").
    for i in range(len(route)):
        for j in range(i + 1, len(route) + 1):
            if _squash(route[i:j]) == rs:
                extra = [*route[:i], *route[j:]]
                if len(extra) <= 2 and not any(t in _VARIANT_WORDS for t in extra):
                    return "loose"
    return None


def _sq(key: str) -> str:
    return key.replace(" ", "")


def _clean_place(name: str) -> str:
    name = clean_area_name(_STARS.sub("", _ENUM.sub("", name)))
    if ":" in name:
        name = name.rsplit(":", 1)[1]
    return name


def place_keys(name: str | None) -> list[str]:
    """Keys a place or area name is known by: the main name, then any '(aka X)' alias."""
    raw = _APOSTROPHE.sub("", name or "")
    aliases = [_AKA.sub("", a) for a in _PAREN.findall(raw)]
    out: list[str] = []
    for n, part in enumerate([_PAREN.sub(" ", raw), *aliases]):
        key = " ".join(_stem(t) for t in place_key(_clean_place(part)).split())
        key = _PLACE_ALIASES.get(key, key)
        if key and len(key) >= (4 if n else 3) and key not in out:
            out.append(key)
    # MP numbers walls in guidebook order ("2 Bridge Buttress") and suffixes regions ("New River
    # Gorge Proper", "Smith Rock State Park"); records use the bare name. "National" stays: "Grand
    # Teton National Park" is not the Grand Teton.
    for key in list(out):
        tokens = key.split()
        while len(tokens) > 1 and tokens[0].isdigit():
            tokens = tokens[1:]
        while len(tokens) > 1 and tokens[-1] in _AREA_SUFFIX:
            tokens = tokens[:-1]
        bare = " ".join(tokens)
        bare = _PLACE_ALIASES.get(bare, bare)
        if len(bare) >= 4 and bare not in out:
            out.append(bare)
    return out


def record_place_keys(place: str, route: Sequence[str]) -> list[str]:
    """Record place segments as keys, general to specific; "The Book of Lumpy Ridge" also gives
    "book" and "lumpy ridge" (owner hint, card c4943). A segment that only restates the route
    ("Cassin Ridge" for the Cassin Ridge) names no place."""
    rkey = " ".join(route)
    out: list[str] = []
    for seg in place.split(","):
        parts = [seg]
        low = seg.lower()
        if " of " in low:
            at = low.index(" of ")
            parts += [seg[:at], seg[at + 4:]]
        for part in parts:
            for key in place_keys(part):
                if key not in out and key != rkey and " ".join(route_tokens(key)) != rkey:
                    out.append(key)
    return out


@dataclass(frozen=True)
class Area:
    area_id: int
    name: str
    state_code: str | None
    lat: float | None
    lon: float | None
    chain: tuple[int, ...]
    routes: int


@dataclass(frozen=True)
class Route:
    route_id: int
    name: str
    area_id: int | None
    state_code: str | None
    chain: tuple[int, ...]
    state_level: bool
    aliases: tuple[str, ...] = ()

    def names(self) -> tuple[str, ...]:
        return (self.name, *self.aliases)


@dataclass
class Catalog:
    routes: dict[int, Route]
    areas: dict[int, Area]
    by_key: dict[str, list[int]] = field(default_factory=dict)
    by_state: dict[str, list[int]] = field(default_factory=dict)
    places: dict[str, list[int]] = field(default_factory=dict)
    # Supplemental routes whose researched facts still carry a 'check' flag: never a confident link.
    checked: frozenset[int] = frozenset()

    @classmethod
    def build(cls, routes: Iterable[Route], areas: Iterable[Area]) -> Catalog:
        cat = cls({r.route_id: r for r in routes}, {a.area_id: a for a in areas})
        by_key: dict[str, list[int]] = defaultdict(list)
        by_state: dict[str, list[int]] = defaultdict(list)
        for r in cat.routes.values():
            for key in {_squash(route_tokens(n)) for n in r.names()}:
                by_key[key].append(r.route_id)
            if r.state_code:
                by_state[r.state_code].append(r.route_id)
        places: dict[str, list[int]] = defaultdict(list)
        for a in cat.areas.values():
            # The state root is compared as a state, not as a place name.
            if len(a.chain) > 1:
                # Spacing-blind: records write "Red Garden Wall" for MP's "Redgarden Wall".
                for key in {_sq(k) for k in place_keys(a.name)}:
                    places[key].append(a.area_id)
        cat.by_key, cat.by_state, cat.places = dict(by_key), dict(by_state), dict(places)
        return cat

    def point(self, route: Route) -> tuple[float, float] | None:
        area = self.areas.get(route.area_id) if route.area_id is not None else None
        return (area.lat, area.lon) if area and area.lat is not None and area.lon is not None else None

    def where(self, route: Route) -> str:
        names = [_clean_place(self.areas[a].name) for a in route.chain[1:] if a in self.areas]
        return f"'{route.name}' ({names[-1] if names else 'no area'}, {route.state_code or '??'})"


@dataclass(frozen=True)
class Proposal:
    accident_id: int
    action: str
    route_id: int | None
    confidence: str
    reason: str
    candidates: tuple[int, ...] = ()
    area_id: int | None = None
    add_key: str | None = None
    level_route_id: int | None = None
    hint: str | None = None


@dataclass(frozen=True)
class Place:
    state: str | None
    foreign: str | None
    anchors: tuple[int, ...]
    keys: tuple[str, ...]
    state_source: str
    # The anchors plus their ancestors the record also names ("Ragged Mountain" above "Main Cliff").
    matched: tuple[int, ...] = ()


def resolve_place(row: HeldRow, route: Sequence[str], catalog: Catalog,
                  backfill: Mapping[int, str] | None = None) -> Place:
    """The record's state (or a reviewed backfill state for a blank one) and the catalog areas its
    place text names. With no state, only areas whose own chain backs the most place segments
    count, and only when they agree on one state."""
    raw, source = (row.state or "").strip(), "record"
    if not raw and backfill and row.accident_id in backfill:
        raw, source = backfill[row.accident_id], "backfill"
    foreign = foreign_state(raw) if raw else None
    code = state_code(raw) if raw and foreign is None else None
    keys = tuple(record_place_keys(row.place_text, route))
    if foreign is not None:
        return Place(None, foreign, (), keys, source)
    hits = {aid for k in keys for aid in catalog.places.get(_sq(k), ())
            if code is None or catalog.areas[aid].state_code == code}
    if not hits:
        return Place(code, None, (), keys, source if raw else "none")

    def support(aid: int) -> int:
        names = {_sq(k) for a in catalog.areas[aid].chain if a in catalog.areas for k in place_keys(catalog.areas[a].name)}
        return sum(1 for k in keys if _sq(k) in names)

    best = max(support(a) for a in hits)
    anchors = tuple(sorted(a for a in hits if support(a) == best))
    if code is None:
        states = {catalog.areas[a].state_code for a in anchors}
        # "Glacier National Park, Mt. Tupper" is Canada, not Montana: with no state, the record's most
        # specific place must itself be one of the areas found.
        last = {_sq(k) for k in record_place_keys(row.place_text.split(",")[-1], route)}
        named_last = any(last & {_sq(k) for k in place_keys(catalog.areas[a].name)} for a in anchors)
        if len(states) != 1 or not named_last:
            return Place(None, None, (), keys, "none")
        code, source = next(iter(states)), "place"
    named = {_sq(k) for k in keys}
    matched = {a for anc in anchors for a in catalog.areas[anc].chain
               if a in catalog.areas and named & {_sq(k) for k in place_keys(catalog.areas[a].name)}} | set(anchors)
    return Place(code, None, anchors, keys, source, tuple(sorted(matched)))


def best_area(place: Place, catalog: Catalog) -> Area | None:
    if not place.anchors:
        return None
    return min((catalog.areas[a] for a in place.anchors), key=lambda a: (a.routes, -len(a.chain), a.area_id))


_REGIONAL = re.compile(r"\b(national|state|provincial) (park|forest|monument|recreation|preserve)|\bwilderness\b|"
                       r"\bconservation area\b|\brecreation area\b|\bnra\b", re.I)


def regional(area: Area) -> bool:
    return bool(_REGIONAL.search(area.name))


@dataclass(frozen=True)
class Scored:
    route: Route
    relation: str
    under: Area | None
    km: float | None


def _score(route: Route, relation: str, place: Place, catalog: Catalog) -> Scored:
    unders = [catalog.areas[a] for a in (place.matched or place.anchors) if a in route.chain]
    under = min(unders, key=lambda a: a.routes) if unders else None
    pt = catalog.point(route)
    # A park's point is a centroid, not a place: "8.9 km from Grand Teton National Park" says nothing.
    kms = [haversine_km(pt[0], pt[1], a.lat, a.lon) for a in (catalog.areas[i] for i in place.anchors)
           if pt and a.lat is not None and a.lon is not None and not regional(a)]
    return Scored(route, relation, under, min(kms) if kms else None)


def _best_relation(route: Sequence[str], r: Route) -> str | None:
    rels = {name_relation(route, route_tokens(n)) for n in r.names()}
    return "exact" if "exact" in rels else ("loose" if "loose" in rels else None)


def candidates(row: HeldRow, route: Sequence[str], place: Place, catalog: Catalog) -> list[tuple[Route, str]]:
    """Same-name routes in the record's state (exact keys anywhere in it, loose matches by scan),
    plus the old link and the legacy route when their names match."""
    out: dict[int, str] = {}
    squash = _squash(route)
    pool = catalog.by_state.get(place.state, []) if place.state else []
    for rid in catalog.by_key.get(squash, ()):
        r = catalog.routes[rid]
        if place.state is None or r.state_code == place.state:
            out[rid] = "exact"
    for rid in pool:
        if rid not in out and (rel := _best_relation(route, catalog.routes[rid])):
            out[rid] = rel
    for old in (row.cleared_id, row.legacy_mp_id):
        if old is not None and old in catalog.routes and old not in out:
            r = catalog.routes[old]
            if (rel := _best_relation(route, r)) and (place.state is None or r.state_code == place.state):
                out[old] = rel
    return [(catalog.routes[rid], rel) for rid, rel in out.items()]


def _add_key(route: Sequence[str], place: Place, catalog: Catalog) -> str:
    area = best_area(place, catalog)
    where = f"area:{area.area_id}" if area else f"place:{place.keys[-1] if place.keys else '?'}"
    region = f"foreign:{place.foreign}" if place.foreign else (place.state or "??")
    return f"{' '.join(route)}@{where}|{region}"


def propose(row: HeldRow, catalog: Catalog, backfill: Mapping[int, str] | None = None,
            researched: Mapping[int, int] | None = None) -> Proposal:
    """researched: accident -> the supplemental route researched for that record (owner 2026-12-21:
    "research and add them"); it stands in for the name-and-place match the record's wording defeats
    ("Mount McKinley" for the added Denali area, "Hogsback" for the South Side)."""
    p = _propose(row, catalog, backfill)
    if row.accident_id in OWNER_PLACE_ONLY:
        return p
    target = (researched or {}).get(row.accident_id)
    if target is not None and target in catalog.routes and p.action != DEFERRED and p.route_id != target:
        r = catalog.routes[target]
        conf = LOW if target in catalog.checked else HIGH
        tail = " Its researched facts are still marked check." if conf == LOW else ""
        return replace(p, action=LINK, route_id=target, confidence=conf, add_key=None,
                       reason=f"Linked to the added route {catalog.where(r)}, researched for this record.{tail}")
    accepted = OWNER_ACCEPTED_LINKS.get(row.accident_id)
    if accepted and p.action == LINK and p.confidence == LOW:
        return replace(p, confidence=HIGH, reason=f"{p.reason} Accepted by the {accepted}.")
    return p


def _place_only(row: HeldRow, catalog: Catalog, backfill: Mapping[int, str] | None) -> Proposal:
    target, note = OWNER_PLACE_ONLY[row.accident_id]
    place = resolve_place(row, route_tokens(row.route_text), catalog, backfill)
    if isinstance(target, int):
        hits = [catalog.areas[target]] if target in catalog.areas else []
    elif isinstance(target, str):
        key = {_sq(k) for k in place_keys(target)}
        hits = [a for a in catalog.areas.values()
                if len(a.chain) > 1 and a.state_code == place.state and key & {_sq(k) for k in place_keys(a.name)}]
        # "Thatchtop Mountain" also keys "Thatchtop Mt (SE aspect)"; the name as the owner wrote it decides.
        if len(hits) > 1:
            hits = [a for a in hits if _clean_place(a.name).strip().lower() == target.lower()] or hits
    else:
        area = best_area(place, catalog)
        hits = [area] if area else []
    if len(hits) != 1:
        return Proposal(row.accident_id, LEAVE, None, LOW, f"Owner: {note}; {len(hits)} areas match, so none is "
                        "linked.", area_id=None)
    a = hits[0]
    return Proposal(row.accident_id, LEAVE, None, HIGH, f"Owner: {note}; the accident keeps the place "
                    f"'{_clean_place(a.name)}' and no route.", area_id=a.area_id)


def _propose(row: HeldRow, catalog: Catalog, backfill: Mapping[int, str] | None = None) -> Proposal:
    if row.accident_id in OWNER_PLACE_ONLY:
        return _place_only(row, catalog, backfill)
    hint = OWNER_ROUTE_HINTS.get(row.accident_id)
    raw_route = hint[0] if hint else (row.route_text or "")
    route = route_tokens(raw_route)
    place = resolve_place(row, route, catalog, backfill)
    area = best_area(place, catalog)
    area_id = area.area_id if area else None
    note = f" Route from the owner's answer: {hint[1]}." if hint else ""
    tail = _state_note(place)

    def mk(action: str, conf: str, reason: str, route_id: int | None = None, cands: Sequence[int] = (),
           add_key: str | None = None, level: int | None = None) -> Proposal:
        return Proposal(row.accident_id, action, route_id, conf, reason + tail + note, tuple(cands), area_id, add_key,
                        level, hint[0] if hint else None)

    if place.foreign is not None:
        # Owner 2026-12-21 (card canada): "record canadian accidents but leave out for now".
        country = _COUNTRIES.get(place.foreign, place.foreign)
        return mk(DEFERRED, HIGH, f"The place is outside the US ({country}); recorded with its province and left out "
                                  "of linking for now (owner, 2026-12-21).")
    if " ".join(route) in _UNNAMED:
        where = f"'{_clean_place(area.name)}'" if area else "its place text"
        return mk(LEAVE, HIGH, f"The record names no route; keep the accident on {where}.")
    found = candidates(row, route, place, catalog)
    ids = [r.route_id for r, _ in found]
    if place.state is None:
        return mk(ADD if route else LEAVE, LOW, "The record has no state and its place matches no single area in our "
                  "route list, so no same-name route can be placed; research needed.", cands=ids,
                  add_key=_add_key(route, place, catalog))
    scored = [_score(r, rel, place, catalog) for r, rel in found if not r.state_level]
    common = generic_name(" ".join(route)) or all(t in _GENERIC_WORDS for t in route)
    near_km = 0.0 if common else NEAR_KM

    def specific(s: Scored) -> bool:
        # "North East Ridge" under "Denali National Park" could be on any of its peaks.
        return s.under is not None and s.under.routes <= BROAD_AREA_ROUTES and not (common and regional(s.under))

    good = [s for s in scored if specific(s) or (s.km is not None and s.km <= near_km and place.anchors)]
    # Owner 2026-12-21 (card c4860): "Horseman" at the Trapps matched "Headless Horseman" there while a
    # plain "Horseman" sat in our list with no crag. A name found only inside a longer one is never a
    # confident pick while a route of exactly the record's name could be at the record's own crag: filed
    # with no crag, or at or near the named place. One plainly elsewhere ("Bongo Fury" in San Diego for
    # an Owens River Gorge record) does not count.
    plain = [_score(r, rel, place, catalog) for r, rel in found if rel == "exact"]
    if good and all(s.relation == "loose" for s in good) and place.anchors:
        if any(p.route.state_level for p in plain):
            good = []
        elif near := [p for p in plain if p.under is not None or (p.km is not None and p.km <= NEAR_KM)]:
            s0 = min(good, key=lambda s: s.km if s.km is not None else 1e9)
            return mk(LINK, LOW, f"Only a longer name matches here ({catalog.where(s0.route)}); a route named exactly "
                                 f"'{raw_route}' is also near: {catalog.where(near[0].route)}.", s0.route.route_id, ids)
    if good:
        good.sort(key=lambda s: (s.relation != "exact", 0 if specific(s) else 1,
                                 s.under.routes if s.under else 10**9, s.km if s.km is not None else 1e9))
        top = good[0]
        rivals = [s for s in good[1:] if s.relation == top.relation and specific(s) == specific(top)
                  and (s.under.area_id if s.under else None) == (top.under.area_id if top.under else None)]
        where = catalog.where(top.route)
        how = "is filed under " + f"'{_clean_place(top.under.name)}'" if specific(top) and top.under else \
            f"is {top.km:.1f} km from '{_clean_place(catalog.areas[place.anchors[0]].name)}'"
        spelled = "" if top.relation == "exact" else f" (spelling differs: record '{raw_route}')"
        if rivals:
            return mk(LINK, LOW, f"{len(rivals) + 1} same-name routes sit at the named place; first is {where}{spelled}.",
                      top.route.route_id, ids)
        if top.route.route_id in catalog.checked:
            return mk(LINK, LOW, f"Route name matches the added route {where}, which {how}; its researched facts are "
                                 "still marked check.", top.route.route_id, ids)
        return mk(LINK, HIGH, f"Route name matches {where}{spelled}, which {how}, a place the record names.",
                  top.route.route_id, ids)
    level = [r for r, _ in found if r.state_level]
    if level and place.anchors:
        return mk(ADD, HIGH, f"Our route list has {catalog.where(level[0])} but filed directly under the state with "
                             f"no crag; add it at '{_clean_place(area.name) if area else '?'}' from the supplemental list.",
                  cands=ids, add_key=_add_key(route, place, catalog), level=level[0].route_id)
    weak = sorted((s for s in scored if (s.under is not None and not (common and regional(s.under)))
                   or (not common and s.km is not None and s.km <= FAR_KM)),
                  key=lambda s: (s.relation != "exact", s.km if s.km is not None else 1e9))
    if weak:
        s = weak[0]
        why = f"only under the broad '{_clean_place(s.under.name)}' ({s.under.routes} routes)" if s.under else \
            f"{s.km:.1f} km from the named place"
        return mk(LINK, LOW, f"Closest same-name route is {catalog.where(s.route)}, {why}.", s.route.route_id, ids)
    if place.anchors:
        # Under a place as broad as Yosemite Valley the route may well be in our list by another name.
        conf = HIGH if area is not None and area.routes <= BROAD_AREA_ROUTES else LOW
        others = f" Same-name routes elsewhere, e.g. {catalog.where(found[0][0])}." if found else ""
        return mk(ADD, conf, f"'{_clean_place(area.name) if area else '?'}' is in our route list but this route is "
                             f"not filed at or near it; add it from the supplemental list.{others}",
                  cands=ids, add_key=_add_key(route, place, catalog))
    if level:
        return mk(ADD, LOW, f"Our route list has {catalog.where(level[0])} filed directly under the state, and the "
                            "record's place is not an area in our list; research its location.",
                  cands=ids, add_key=_add_key(route, place, catalog), level=level[0].route_id)
    return mk(ADD, LOW, "Neither the route nor the record's place is in our route list for this state; research "
                        "needed.", cands=ids, add_key=_add_key(route, place, catalog))


def _state_note(place: Place) -> str:
    if place.state_source == "backfill":
        return " The record has no state; the state comes from the state-backfill proposal."
    if place.state_source == "place":
        return " The record has no state; the state is the one its named place sits in."
    return ""


def propose_all(rows: Sequence[HeldRow], catalog: Catalog, backfill: Mapping[int, str] | None = None,
                researched: Mapping[int, int] | None = None) -> list[Proposal]:
    return [propose(r, catalog, backfill, researched) for r in rows]


def outcome(p: Proposal) -> str:
    if p.confidence != HIGH:
        return "unsure"
    return {LINK: "link", ADD: "add_route", LEAVE: "leave_unlinked", DEFERRED: "deferred_foreign"}[p.action]


CATALOG_ROUTES_SQL = text(
    "SELECT c.route_id, m.name, c.area_id FROM canonical_routes c JOIN mp_routes m ON m.mp_route_id = c.route_id "
    "WHERE NOT c.is_boulder"
)
CATALOG_AREAS_SQL = text(
    "SELECT a.area_id, l.name, a.state_code, a.lat, a.lon, a.path::text FROM canonical_areas a "
    "JOIN mp_locations l ON l.mp_id = a.area_id"
)


def build_catalog(route_rows: Iterable[Sequence[object]], area_rows: Iterable[Sequence[object]],
                  state_level: frozenset[int]) -> Catalog:
    raw_areas = [(int(str(i)), str(n or ""), s, la, lo, [int(x) for x in str(p).split(".")] if p else [])
                 for i, n, s, la, lo, p in area_rows]
    chains = {i: c for i, _, _, _, _, c in raw_areas}
    raw_routes = [(int(str(i)), str(n or ""), None if a is None else int(str(a))) for i, n, a in route_rows]
    sizes: Counter[int] = Counter(x for _, _, a in raw_routes if a is not None for x in chains.get(a, ()))
    areas = [Area(i, n, None if s is None else str(s), None if la is None else float(str(la)),
                  None if lo is None else float(str(lo)), tuple(c), sizes[i]) for i, n, s, la, lo, c in raw_areas]
    by_id = {a.area_id: a for a in areas}
    routes = [Route(i, n, a, by_id[a].state_code if a in by_id else None, tuple(chains.get(a, ())) if a is not None else (),
                    i in state_level) for i, n, a in raw_routes]
    return Catalog.build(routes, areas)


async def load_catalog(conn: AsyncConnection) -> Catalog:
    level = await _state_level_routes(conn)
    return build_catalog((await conn.execute(CATALOG_ROUTES_SQL)).all(), (await conn.execute(CATALOG_AREAS_SQL)).all(),
                         level)


def read_researched(path: Path) -> dict[int, int]:
    import csv

    with path.open(newline="", encoding="utf-8") as fh:
        out = {int(r["accident_id"]): int(r["route_id"]) for r in csv.DictReader(fh)}
    if any(v < SUPPLEMENTAL_ID_FLOOR for v in out.values()):
        raise ValueError(f"{path.name}: a researched route id below {SUPPLEMENTAL_ID_FLOOR} is not a supplemental route")
    return out


def with_supplemental(catalog: Catalog, routes: Sequence[SuppRoute]) -> Catalog:
    """The catalog plus the reviewed supplemental routes, placed as the loader would place them
    (app.pipelines.supplemental_catalog: own area under the state root), so a proposal can link to a
    route before it is applied. Withdrawn rows are left out."""
    roots = {a.state_code: a for a in catalog.areas.values() if len(a.chain) == 1 and a.state_code}
    active = [r for r in routes if r.status == "active"]
    sizes = Counter(r.area_id for r in active if r.route_id is not None)
    areas = dict(catalog.areas)
    extra: list[Route] = []
    for r in active:
        root = roots[r.state_code]
        areas.setdefault(r.area_id, Area(r.area_id, r.area_name, r.state_code, r.lat, r.lon, (root.area_id, r.area_id),
                                         sizes[r.area_id] if r.route_id is not None else 0))
        if r.route_id is not None:
            extra.append(Route(r.route_id, r.name, r.area_id, r.state_code, (root.area_id, r.area_id), False, r.aliases))
    merged = Catalog.build([*catalog.routes.values(), *extra], areas.values())
    merged.checked = frozenset(r.route_id for r in active if r.check and r.route_id is not None)
    return merged


KEPT_SQL = text(
    "SELECT a.accident_id, a.state, a.mountain, a.location, a.route, a.mp_route_id FROM accidents a "
    "WHERE a.mp_route_id IS NOT NULL"
)


async def load_kept_conflicts(conn: AsyncConnection) -> list[HeldRow]:
    """Kept links whose older record names a different MP route (R10's `legacy_conflict`), as rows
    for the same proposal logic; `cleared_id` carries the kept link."""
    legacy = {r.accident_id: _legacy_id(r.legacy_mp_id) for r in await _legacy_rows(conn)}
    out = []
    for aid, s, m, loc, rt, mp in (await conn.execute(KEPT_SQL)).all():
        old = legacy.get(int(aid))
        if old is not None and old != int(mp):
            out.append(HeldRow(int(aid), "kept_conflict", None, s, place_text(m, loc), rt, None, int(mp), old))
    return out


EXPORT_COLUMNS = ["accident_id", "hold", "r3_method", "proposal", "route_id", "route_name", "route_state",
                  "route_area", "area_id", "area_name", "add_key", "level_route_id", "confidence", "reason",
                  "candidate_ids", "old_link_id", "legacy_mp_id", "owner_hint", "held_version"]


def export_rows(proposals: Sequence[Proposal], catalog: Catalog, held: Mapping[int, HeldRow]) -> list[dict[str, object]]:
    rows = []
    for p in proposals:
        r = catalog.routes.get(p.route_id) if p.route_id is not None else None
        a = catalog.areas.get(p.area_id) if p.area_id is not None else None
        rows.append({
            "accident_id": p.accident_id, "hold": held[p.accident_id].hold, "r3_method": held[p.accident_id].r3_method,
            "proposal": p.action, "route_id": p.route_id, "route_name": r.name if r else None,
            "route_state": r.state_code if r else None,
            "route_area": " > ".join(_clean_place(catalog.areas[x].name) for x in r.chain[1:] if x in catalog.areas)
            if r else None,
            "area_id": p.area_id, "area_name": _clean_place(a.name) if a else None, "add_key": p.add_key,
            "level_route_id": p.level_route_id, "confidence": p.confidence, "reason": p.reason,
            "candidate_ids": " ".join(str(i) for i in p.candidates), "old_link_id": held[p.accident_id].cleared_id,
            "legacy_mp_id": held[p.accident_id].legacy_mp_id, "owner_hint": p.hint, "held_version": HELD_VERSION,
        })
    return rows


def summary(proposals: Sequence[Proposal], held: Mapping[int, HeldRow]) -> dict[str, object]:
    return {
        "rows": len(proposals),
        "by_proposal": dict(sorted(Counter(f"{p.action}/{p.confidence}" for p in proposals).items())),
        "by_outcome": dict(sorted(Counter(outcome(p) for p in proposals).items())),
        "state_level_rows": dict(sorted(Counter(outcome(p) for p in proposals
                                                if held[p.accident_id].r3_method == "state_level_route").items())),
        "routes_to_add": len({p.add_key for p in proposals if p.action == ADD}),
        "links_to_added_routes": sum(1 for p in proposals if p.action == LINK and (p.route_id or 0) >= SUPPLEMENTAL_ID_FLOOR),
        "held_version": HELD_VERSION,
    }


def kept_summary(proposals: Sequence[Proposal], rows: Mapping[int, HeldRow]) -> dict[str, object]:
    def verdict(p: Proposal) -> str:
        r = rows[p.accident_id]
        if p.action == LINK and p.route_id == r.cleared_id:
            return "agrees_with_kept_link"
        if p.action == LINK and p.route_id == r.legacy_mp_id:
            return "agrees_with_older_record"
        if p.action == LINK:
            return "a_third_route"
        return p.action

    return {"rows": len(proposals),
            "by_verdict": dict(sorted(Counter(f"{verdict(p)}/{p.confidence}" for p in proposals).items())),
            "held_version": HELD_VERSION}


async def run(conn: AsyncConnection, out: Path, overwrite: bool, state_file: Path | None,
              kept_out: Path | None, supplemental_file: Path | None = None,
              supplemental_links: Path | None = None) -> dict[str, object]:
    from app.data.repair import state_backfill
    from app.pipelines import supplemental_catalog

    backfill = state_backfill.resolve(state_backfill.read_backfill(state_file), accept_unreviewed_sure=True) \
        if state_file else {}
    held = await load_held(conn)
    catalog = await load_catalog(conn)
    if supplemental_file is not None:
        catalog = with_supplemental(catalog, supplemental_catalog.read_file(supplemental_file))
    researched = read_researched(supplemental_links) if supplemental_links else {}
    proposals = propose_all(held, catalog, backfill, researched)
    by_id = {h.accident_id: h for h in held}
    review._write(out, export_rows(proposals, catalog, by_id), EXPORT_COLUMNS, "owner_decision", overwrite=overwrite)
    result = summary(proposals, by_id) | {"out": str(out), "backfill_states_used": len(backfill)}
    if kept_out is not None:
        kept = await load_kept_conflicts(conn)
        kept_by_id = {k.accident_id: k for k in kept}
        kept_props = propose_all(kept, catalog)
        review._write(kept_out, export_rows(kept_props, catalog, kept_by_id), EXPORT_COLUMNS, "owner_decision",
                      overwrite=overwrite)
        result |= {"kept_conflicts": kept_summary(kept_props, kept_by_id), "kept_out": str(kept_out)}
    return result


async def _main(args: argparse.Namespace) -> None:
    result = await read_only(analyst_engine(), lambda conn: run(
        conn, Path(args.out), bool(args.overwrite), Path(args.state_file) if args.state_file else None,
        Path(args.kept_out) if args.kept_out else None,
        Path(args.supplemental_file) if args.supplemental_file else None,
        Path(args.supplemental_links) if args.supplemental_links else None))
    print(json.dumps(result, sort_keys=True))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.data.repair.held_links_v2",
                                     description="Proposals only: nothing is written to the database.")
    parser.add_argument("--out", required=True, help="proposal CSV under data/review/ (gitignored)")
    parser.add_argument("--state-file", help="state-backfill proposal CSV; its 'sure' rows fill blank states")
    parser.add_argument("--supplemental-file", help="the reviewed data/manual/supplemental_routes.csv, merged in memory")
    parser.add_argument("--supplemental-links",
                        help="review CSV accident_id -> route_id of the supplemental route researched for that record")
    parser.add_argument("--kept-out", help="also propose for the kept links that disagree with the older record")
    parser.add_argument("--overwrite", action="store_true", help="replace existing output files")
    return parser


if __name__ == "__main__":
    asyncio.run(_main(build_parser().parse_args()))
