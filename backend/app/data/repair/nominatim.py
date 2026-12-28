"""OSM Nominatim lookups for rule r3o, kept apart from the database: `fetch` reads a query list
that `python -m app.data.repair r3o-queries` wrote, calls the public Nominatim API at most once a
second, and caches every answer in a gitignored JSON file. r3o reads only that cache, so the rule
itself never touches the network and reruns offline.

Usage policy (https://operations.osmfoundation.org/policies/nominatim/, read 2026-12-22): an
identifying User-Agent, at most 1 request/s, results cached, no bulk or systematic geocoding
beyond a small one-off batch. Results are ODbL 1.0 data (attribution and share-alike); the
cache records the attribution beside the answers, and DATA_LICENSE.md says what it obliges.

python -m app.data.repair.nominatim fetch --queries FILE [--cache FILE] [--max N]
    [--live --contact <project contact URL>]
Without --live it is a dry run: it counts uncached queries and estimates the time, no network."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from app.pipelines import _version
from app.pipelines.gnis import state_code

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
# The policy's ceiling is 1/s; the margin absorbs clock jitter between the sleep and the send.
MIN_INTERVAL_S = 1.1
ATTRIBUTION = "Data © OpenStreetMap contributors, ODbL 1.0, https://www.openstreetmap.org/copyright"
LICENCE = "ODbL-1.0"
QUERY_PARAMS: Mapping[str, str] = {"format": "jsonv2", "addressdetails": "1", "limit": "5", "countrycodes": "us"}
_REPO = Path(__file__).resolve().parents[4]
CACHE_DIR = _REPO / "data" / "geocode_cache"
CACHE_PATH = CACHE_DIR / "nominatim.json"
QUERIES_PATH = CACHE_DIR / "nominatim_queries.json"
# Only outdoor features can be a confident point (review 2026-12-22): a free-text query also matches
# namesakes (a road, a shop, a town, a climbing gym, which OSM tags leisure=sports_centre), and a
# town or county is the very centroid problem R3 labels. Everything else is a review candidate.
OUTDOOR_CATEGORIES = frozenset({"natural"})
OUTDOOR_TYPES: Mapping[str, frozenset[str]] = {
    "leisure": frozenset({"nature_reserve", "park"}),
    "boundary": frozenset({"protected_area", "national_park"}),
    "tourism": frozenset({"viewpoint", "alpine_hut", "wilderness_hut", "camp_site", "picnic_site"}),
}
# Status codes after which the policy expects a client to stop, not retry.
STOP_STATUSES = frozenset({403, 429})
# A server that stops answering at all may be blocking us; keep asking and the block can get longer.
MAX_CONSECUTIVE_FAILURES = 3


@dataclass(frozen=True)
class Place:
    ref: str
    name: str
    category: str
    kind: str
    state: str | None
    lat: float
    lon: float

    @property
    def outdoor(self) -> bool:
        return self.category in OUTDOOR_CATEGORIES or self.kind in OUTDOOR_TYPES.get(self.category, frozenset())


def query_for(location: str | None, mountain: str | None, state: str | None) -> str | None:
    """The text the 2026-02 Google script sent ("<location>, <state>"), so both geocoders are asked
    the same question; the mountain field stands in when a record has no location."""
    place = (location or "").strip() or (mountain or "").strip()
    region = (state or "").strip()
    if not place or not region:
        return None
    return f"{place}, {region}"


def user_agent(contact: str) -> str:
    # The policy wants a way to reach the operator; a project URL does that without a personal address.
    parsed = urlparse(contact)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or "@" in contact:
        raise SystemExit("--contact must be a project http(s) URL, never an email address")
    return f"SafeAscent-open-points/{_version()} (+{contact})"


def _place_state(address: Mapping[str, Any]) -> str | None:
    iso = str(address.get("ISO3166-2-lvl4") or "")
    if iso.startswith("US-"):
        return state_code(iso[3:])
    return state_code(str(address.get("state") or ""))


def trim_result(raw: Mapping[str, Any]) -> dict[str, Any]:
    """The fields r3o reads, nothing else (no licence-carrying extras such as extratags)."""
    address = raw.get("address")
    if not isinstance(address, Mapping):
        address = {}
    return {
        "osm_type": str(raw.get("osm_type") or ""),
        "osm_id": int(raw.get("osm_id") or 0),
        "lat": float(raw["lat"]),
        "lon": float(raw["lon"]),
        "name": str(raw.get("name") or raw.get("display_name") or ""),
        "category": str(raw.get("category") or raw.get("class") or ""),
        "type": str(raw.get("type") or ""),
        "state": _place_state(address),
    }


def places(results: Iterable[Mapping[str, Any]]) -> list[Place]:
    out = []
    for r in results:
        prefix = (str(r.get("osm_type")) or "x")[:1].lower()
        out.append(Place(f"osm:{prefix}{int(r['osm_id'])}", str(r.get("name") or ""), str(r.get("category") or ""),
                         str(r.get("type") or ""), r.get("state"), float(r["lat"]), float(r["lon"])))
    return out


def load_cache(path: Path = CACHE_PATH) -> dict[str, list[dict[str, Any]]]:
    """Query -> trimmed results. A missing file is an empty cache."""
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("licence") != LICENCE:
        raise SystemExit(f"{path} carries no {LICENCE} licence record: not a Nominatim cache this module wrote")
    return {str(q): list(e["results"]) for q, e in data.get("entries", {}).items()}


def _save(path: Path, entries: Mapping[str, Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"attribution": ATTRIBUTION, "licence": LICENCE, "source": NOMINATIM_URL, "entries": entries}
    # Written whole after every answer, through a rename, so an interrupted run loses at most one call.
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".nominatim-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(body, fh, sort_keys=True, indent=1)
    os.replace(tmp, path)


Getter = Callable[[str, Mapping[str, str], Mapping[str, str]], tuple[int, Any]]


def _httpx_get(url: str, params: Mapping[str, str], headers: Mapping[str, str]) -> tuple[int, Any]:
    # A connect timeout ended the 2026-12-22 live run after 250 of 324 queries; it is a failed query, not a crash.
    try:
        response = httpx.get(url, params=dict(params), headers=dict(headers), timeout=30.0)
    except httpx.TransportError as exc:
        raise RuntimeError(f"Nominatim unreachable: {type(exc).__name__}") from exc
    return response.status_code, response.json() if response.status_code == 200 else None


class Fetcher:
    """One request at a time, never closer than MIN_INTERVAL_S to the previous one."""

    def __init__(
        self, contact: str, get: Getter = _httpx_get,
        clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._headers = {"User-Agent": user_agent(contact)}
        self._get, self._clock, self._sleep = get, clock, sleep
        self._last: float | None = None

    def search(self, query: str) -> list[dict[str, Any]]:
        if self._last is not None:
            wait = MIN_INTERVAL_S - (self._clock() - self._last)
            if wait > 0:
                self._sleep(wait)
        self._last = self._clock()
        status, body = self._get(NOMINATIM_URL, {**QUERY_PARAMS, "q": query}, self._headers)
        if status in STOP_STATUSES:
            raise SystemExit(f"Nominatim answered {status}: stopping, as its usage policy asks")
        if status != 200 or not isinstance(body, list):
            raise RuntimeError(f"Nominatim answered {status}")
        return [trim_result(r) for r in body]


def run_fetch(
    queries: Sequence[str], *, cache_path: Path = CACHE_PATH, fetcher: Fetcher | None = None, max_queries: int | None = None,
) -> dict[str, object]:
    """Dry run when `fetcher` is None. A failed call is not cached, so the next run asks again."""
    entries: dict[str, dict[str, Any]] = {}
    if cache_path.exists():
        load_cache(cache_path)
        entries = json.loads(cache_path.read_text(encoding="utf-8"))["entries"]
    unique = list(dict.fromkeys(queries))
    missing = [q for q in unique if q not in entries]
    todo = missing if max_queries is None else missing[:max_queries]
    summary: dict[str, object] = {
        "queries": len(unique), "cached": len(unique) - len(missing), "to_fetch": len(todo),
        "estimated_seconds": round(len(todo) * MIN_INTERVAL_S), "attribution": ATTRIBUTION,
    }
    if fetcher is None:
        return summary | {"mode": "dry_run"}
    fetched = failed = in_a_row = 0
    for query in todo:
        try:
            results = fetcher.search(query)
        except RuntimeError:
            failed += 1
            in_a_row += 1
            if in_a_row >= MAX_CONSECUTIVE_FAILURES:
                return summary | {"mode": "live", "fetched": fetched, "failed": failed, "stopped": "consecutive_failures"}
            continue
        in_a_row = 0
        entries[query] = {"fetched_at": datetime.now(UTC).isoformat(timespec="seconds"), "results": results}
        _save(cache_path, entries)
        fetched += 1
    return summary | {"mode": "live", "fetched": fetched, "failed": failed}


def main(argv: Sequence[str] | None = None) -> dict[str, object]:
    parser = argparse.ArgumentParser(prog="python -m app.data.repair.nominatim")
    parser.add_argument("step", choices=["fetch"])
    parser.add_argument("--queries", type=Path, default=QUERIES_PATH, help="JSON list written by r3o-queries")
    parser.add_argument("--cache", type=Path, default=CACHE_PATH)
    parser.add_argument("--max", type=int, default=None, dest="max_queries", help="fetch at most N uncached queries")
    parser.add_argument("--live", action="store_true", help="call Nominatim (default: dry run, no network)")
    parser.add_argument("--contact", help="--live: project contact URL for the User-Agent (never an email)")
    args = parser.parse_args(argv)
    queries = json.loads(args.queries.read_text(encoding="utf-8"))
    if not isinstance(queries, list) or not all(isinstance(q, str) for q in queries):
        raise SystemExit(f"{args.queries} is not a JSON list of query strings")
    fetcher = None
    if args.live:
        if not args.contact:
            raise SystemExit("--live needs --contact <project contact URL>")
        fetcher = Fetcher(args.contact)
    return run_fetch(queries, cache_path=args.cache, fetcher=fetcher, max_queries=args.max_queries)


if __name__ == "__main__":
    print(json.dumps(main(), sort_keys=True))
