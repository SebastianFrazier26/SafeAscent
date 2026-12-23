"""Per-IP fixed-window rate limits on the public API (owner ruling 2026-12-22: "keep only what the
pages need, with rate limits").

A small ASGI middleware rather than slowapi: slowapi's per-route limits are decorators that need a
`request: Request` parameter on every endpoint, and three path classes do not justify that. Counts
live in the cache Redis so every worker process and replica shares one budget; if Redis is
unreachable the limiter falls back to a per-process count (looser, never a reason to refuse)."""

from __future__ import annotations

import ipaddress
import logging
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)

WINDOW_SECONDS = 60


@dataclass(frozen=True)
class Rule:
    name: str
    limit: int


# The map payloads are several MB each and the page loads one per date/season change.
MAP = Rule("map", 30)
# Typeahead: debounced to one call per 300 ms of typing, two endpoints per keystroke pause.
SEARCH = Rule("search", 120)
# Endpoints that call Open-Meteo or the elevation service live: a forecast alone is seven calls, so this class
# bounds what one client can spend of the outbound quota and the threadpool.
OUTBOUND = Rule("outbound", 30)
DEFAULT = Rule("api", 300)
MAP_PATHS = ("/mp-routes/map", "/mp-routes/map-with-safety", "/mp-routes/map-with-safety/compact")
SEARCH_PATHS = ("/mp-routes", "/locations")
# Route detail is here too: it fetches the route's elevation live.
OUTBOUND_PATH = re.compile(r"^/mp-routes/(\d+|[^/]+/(forecast|time-of-day|historical-trends))$")


def rule_for(path: str, api_prefix: str) -> Rule | None:
    if not path.startswith(api_prefix + "/"):
        return None
    sub = path[len(api_prefix):].rstrip("/")
    if sub == "/health":
        return None
    if sub in MAP_PATHS:
        return MAP
    if sub in SEARCH_PATHS:
        return SEARCH
    if OUTBOUND_PATH.match(sub):
        return OUTBOUND
    return DEFAULT


def forwarded_for(scope: Scope) -> list[str] | None:
    """Every X-Forwarded-For entry in order, across repeated header lines (a client can send its own
    line ahead of the proxy's; reading only one line would let it choose the address). None when
    the header is absent."""
    values = [v.decode("latin-1") for n, v in scope.get("headers", []) if n == b"x-forwarded-for"]
    if not values:
        return None
    return [h.strip() for h in ",".join(values).split(",") if h.strip()]


def bucket(address: str) -> str:
    """The unit a budget is kept for: an IPv4 address, or an IPv6 /64 (one subscriber's prefix;
    per-address IPv6 budgets are free to multiply). Anything unparseable is its own bucket."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.IPv6Network(f"{ip}/64", strict=False))
    return str(ip)


def client_ip(scope: Scope, trusted_hops: int) -> str:
    """The socket peer, or with trusted_hops = N behind N proxies that each append to
    X-Forwarded-For, the Nth entry from the right. Entries left of that are client-supplied and
    could name anyone, so they are never read."""
    peer = scope.get("client")
    fallback = peer[0] if peer else "unknown"
    if trusted_hops <= 0:
        return fallback
    hops = forwarded_for(scope)
    if not hops or len(hops) < trusted_hops:
        return fallback
    return hops[-trusted_hops]


class Store(Protocol):
    async def hit(self, key: str, ttl: int) -> int: ...


class MemoryStore:
    # Expired keys are swept at most this often, not on every hit, so a burst of new clients costs
    # one pass per interval rather than one per request.
    SWEEP_SECONDS = 30.0

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._counts: dict[str, tuple[float, int]] = {}
        self._clock = clock
        self._next_sweep = clock() + self.SWEEP_SECONDS
        self.sweeps = 0

    async def hit(self, key: str, ttl: int) -> int:
        now = self._clock()
        if now >= self._next_sweep:
            self._counts = {k: v for k, v in self._counts.items() if v[0] > now}
            self._next_sweep = now + self.SWEEP_SECONDS
            self.sweeps += 1
        expires, n = self._counts.get(key, (now + ttl, 0))
        if expires <= now:
            expires, n = now + ttl, 0
        self._counts[key] = (expires, n + 1)
        return n + 1


class RedisStore:
    # After a failure the local count is used for this long, so a Redis outage costs one connect
    # timeout per process per interval instead of one per request.
    RETRY_SECONDS = 30.0

    def __init__(self, client: Any, fallback: Store, clock: Callable[[], float] = time.monotonic) -> None:
        self._client = client
        self._fallback = fallback
        self._clock = clock
        self._down_until = 0.0

    async def hit(self, key: str, ttl: int) -> int:
        if self._clock() < self._down_until:
            return await self._fallback.hit(key, ttl)
        try:
            # SET NX EX then INCR (INCR keeps the TTL): works on any Redis since 2.6.12, where EXPIRE's
            # NX flag needs 7.0 and the cache Redis's version is the host's choice.
            async with self._client.pipeline(transaction=True) as pipe:
                pipe.set(key, 0, ex=ttl, nx=True)
                pipe.incr(key)
                _, count = await pipe.execute()
            return int(count)
        except Exception as e:  # noqa: BLE001 - any Redis failure degrades to the local count
            logger.warning("rate limit store unavailable, counting per process: %s", type(e).__name__)
            self._down_until = self._clock() + self.RETRY_SECONDS
            return await self._fallback.hit(key, ttl)


_store: Store | None = None


def get_store() -> Store:
    global _store
    if _store is None:
        from app.config import settings

        _store = redis_store(settings.cache_redis_url)
    return _store


def set_store(store: Store | None) -> None:
    global _store
    _store = store


class RateLimitMiddleware:
    def __init__(self, app: ASGIApp, *, api_prefix: str, trusted_hops: int, enabled: bool = True,
                 store: Store | None = None, clock: Callable[[], float] = time.time) -> None:
        self.app = app
        self.enabled = enabled
        self.store = store
        self.api_prefix = api_prefix
        self.trusted_hops = trusted_hops
        self.clock = clock
        self._warned_forwarded = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not self.enabled or scope["type"] != "http" or scope.get("method") == "OPTIONS":
            await self.app(scope, receive, send)
            return
        rule = rule_for(scope["path"], self.api_prefix)
        if rule is None:
            await self.app(scope, receive, send)
            return
        if self.trusted_hops <= 0 and not self._warned_forwarded and forwarded_for(scope) is not None:
            self._warned_forwarded = True
            logger.warning("X-Forwarded-For present but RATE_LIMIT_TRUSTED_PROXY_HOPS is 0: every client behind "
                           "the proxy shares one rate-limit budget (DEPLOYMENT.md, first-deploy check)")
        now = self.clock()
        window = int(now // WINDOW_SECONDS)
        ip = bucket(client_ip(scope, self.trusted_hops))
        count = await (self.store or get_store()).hit(f"rl:{rule.name}:{ip}:{window}", WINDOW_SECONDS + 5)
        if count > rule.limit:
            retry_after = max(1, math.ceil((window + 1) * WINDOW_SECONDS - now))
            body = b'{"detail":"Too many requests"}'
            await send({"type": "http.response.start", "status": 429, "headers": [
                (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                (b"retry-after", str(retry_after).encode())]})
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


def redis_store(url: str) -> Store:
    import redis.asyncio as aioredis

    client = aioredis.from_url(url, socket_connect_timeout=1, socket_timeout=1)
    return RedisStore(client, fallback=MemoryStore())
