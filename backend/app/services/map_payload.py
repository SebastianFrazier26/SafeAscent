"""The compact map payload: every map route with only the fields the map draws, serialized and
gzipped once per (model version, score date, season) and reused until it ages out.

Process-local, not Redis: the gzipped body is several MB, each API worker rebuilds it at most once
per TTL, and nothing else reads it. The key is the date the response represents, never its month,
so the cache stays correct when stored scores become daily rows."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from app.services import model_scores
from app.services.risk_bands import check_score_status

# Bounds staleness after a promotion or catalog change that the key cannot see (both rare); a
# promotion changes the version and so the key immediately.
TTL_SECONDS = 600
MAX_ENTRIES = 8
GZIP_LEVEL = 6
CACHE_CONTROL = "public, max-age=300"
# Bounds the cache key space: any date outside this many days of today is refused, not built. Stored
# scores are per month today and per day for a short horizon once daily scores land; a year either
# side covers both.
MAX_DATE_OFFSET_DAYS = 366


def today() -> date:
    """The server's date for the default target_date and the bound; one seam tests pin."""
    return date.today()

Season = Literal["rock", "winter"]


@dataclass(frozen=True)
class MapKey:
    model_version: str | None
    score_date: date
    season: Season
    # The published daily run serving the date (spec 2026-12-22): a new nightly run changes the key at
    # once, as a promotion does, instead of serving the previous night's ranks until the TTL.
    daily_run_id: int | None = None


@dataclass(frozen=True)
class MapPayload:
    gzipped: bytes
    etag: str
    raw_size: int

    @property
    def gzip_etag(self) -> str:
        # The gzipped bytes are a different representation of the same body, so they get their own
        # strong validator (RFC 9110 8.8.3); the identity form keeps the body hash.
        return self.etag[:-1] + '-gz"'


def compact_safety(stored: model_scores.StoredScore | None) -> dict[str, Any] | None:
    """The four fields the map reads. color_code stays: the frontend's routeSafetyProps tells
    insufficient (gray) from unavailable by it. Held to the same score/status contract as
    SafetyScore, so a compact marker can never show a shape the full payload would refuse."""
    if stored is None:
        return None
    risk_score, color_code, data_status = model_scores.to_risk(stored)
    check_score_status(risk_score, color_code, data_status)
    return {
        "risk_score": risk_score,
        "color_code": color_code,
        "data_status": data_status,
        # The served confidence, not the month row's: a daily score's is the lower of the model's and the
        # lead day's, and the map must show what the detail panel shows.
        "confidence": model_scores.score_fields(stored)["confidence"] if data_status == "ok" else None,
        # Owner Q10: the map labels a monthly score as monthly, so the basis rides along with every marker.
        "score_basis": stored.score_basis,
    }


def build_body(rows: Iterable[Any], scores: Mapping[int, model_scores.StoredScore], meta: dict[str, Any]) -> bytes:
    routes = []
    stored_n = missing_n = insufficient_n = 0
    for row in rows:
        safety = compact_safety(scores.get(row.mp_route_id))
        if safety is None:
            missing_n += 1
        else:
            stored_n += 1
            if safety["data_status"] == "insufficient_data":
                insufficient_n += 1
        routes.append({
            "mp_route_id": row.mp_route_id,
            "name": row.name,
            "latitude": row.latitude,
            "longitude": row.longitude,
            "grade": row.grade,
            "type": row.type,
            "safety": safety,
        })
    full_meta = {**meta, "total_routes": len(routes), "cached_routes": stored_n, "computed_routes": 0,
                 "missing_routes": missing_n, "insufficient_routes": insufficient_n}
    return json.dumps({"routes": routes, "meta": full_meta}, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode()


def pack(body: bytes) -> MapPayload:
    etag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
    return MapPayload(gzipped=gzip.compress(body, compresslevel=GZIP_LEVEL, mtime=0), etag=etag,
                      raw_size=len(body))


def etag_matches(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match:
        return False
    tags = {t.strip().removeprefix("W/") for t in if_none_match.split(",")}
    return "*" in tags or etag in tags


class PayloadCache:
    def __init__(self, ttl: float = TTL_SECONDS, max_entries: int = MAX_ENTRIES,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._ttl = ttl
        self._max = max_entries
        self._clock = clock
        self._entries: OrderedDict[MapKey, tuple[float, MapPayload]] = OrderedDict()
        self._locks: dict[MapKey, asyncio.Lock] = {}

    def _prune_locks(self) -> None:
        for key in [k for k, lock in self._locks.items() if k not in self._entries and not lock.locked()]:
            del self._locks[key]

    def clear(self) -> None:
        self._entries.clear()
        self._locks.clear()

    def _fresh(self, key: MapKey) -> MapPayload | None:
        hit = self._entries.get(key)
        if hit is None:
            return None
        built_at, payload = hit
        if self._clock() - built_at > self._ttl:
            del self._entries[key]
            lock = self._locks.get(key)
            if lock is not None and not lock.locked():
                del self._locks[key]
            return None
        self._entries.move_to_end(key)
        return payload

    async def get_or_build(self, key: MapKey, build: Callable[[], Awaitable[MapPayload]]) -> MapPayload:
        payload = self._fresh(key)
        if payload is not None:
            return payload
        # One build per key at a time: concurrent first loads wait for it instead of each running
        # the multi-second query.
        lock = self._locks.setdefault(key, asyncio.Lock())
        try:
            async with lock:
                payload = self._fresh(key)
                if payload is None:
                    payload = await build()
                    self._entries[key] = (self._clock(), payload)
                    self._entries.move_to_end(key)
                    while len(self._entries) > self._max:
                        self._entries.popitem(last=False)
        finally:
            # Locks of evicted, expired or failed keys go once nobody holds them.
            self._prune_locks()
        return payload


cache = PayloadCache()
