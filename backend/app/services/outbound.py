"""Blocking outbound calls (Open-Meteo, elevation) run in threads of their own limiter.

They would otherwise share anyio's default 40-thread pool with the map payload's serialization and
everything else run_in_threadpool carries: one forecast holds seven threads for up to 10 s each,
so a handful of slow forecasts could leave the map build waiting for a thread. Separate limiter,
separate budget; per process, so it scales with WEB_CONCURRENCY."""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any, TypeVar

import anyio
import anyio.lowlevel
import anyio.to_thread

T = TypeVar("T")

OUTBOUND_THREADS = 16
# One limiter per event loop (a CapacityLimiter belongs to the loop it was made on), as Starlette's
# GZipMiddleware keeps its own.
_limiter: anyio.lowlevel.RunVar[anyio.CapacityLimiter] = anyio.lowlevel.RunVar("outbound_limiter")


def _get_limiter() -> anyio.CapacityLimiter:
    try:
        return _limiter.get()
    except LookupError:
        limiter = anyio.CapacityLimiter(OUTBOUND_THREADS)
        _limiter.set(limiter)
        return limiter


async def run_outbound(fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    return await anyio.to_thread.run_sync(functools.partial(fn, *args, **kwargs), limiter=_get_limiter())
