"""Sentry error tracking for the API (owner approval 2026-12-22: free plan, no personal data).

Off unless SENTRY_DSN is set. Two layers keep personal data out: the SDK's data_collection (3.x's
replacement for send_default_pii) is told to collect none of it, and before_send strips whatever
an integration attaches anyway, so a future SDK default cannot widen what leaves the process."""

from __future__ import annotations

from typing import Any

# Everything a request event may carry beyond method and path.
_REQUEST_KEYS_KEPT = ("method", "url")
DATA_COLLECTION: dict[str, Any] = {
    "user_info": False,
    "cookies": {"mode": "off"},
    "http_headers": {"request": {"mode": "off"}},
    "http_bodies": [],
    "url_query_params": {"mode": "off"},
    "database_query_data": False,
    "stack_frame_variables": False,
}


def scrub(event: dict[str, Any], _hint: Any = None) -> dict[str, Any]:
    request = event.get("request")
    if isinstance(request, dict):
        url = request.get("url")
        kept = {k: request[k] for k in _REQUEST_KEYS_KEPT if k in request}
        if isinstance(url, str):
            kept["url"] = url.split("?", 1)[0]
        event["request"] = kept
    event.pop("user", None)
    for frame_holder in _frames(event):
        frame_holder.pop("vars", None)
    return event


def _frames(event: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for value in (event.get("exception") or {}).get("values") or []:
        out.extend((value.get("stacktrace") or {}).get("frames") or [])
    for thread in (event.get("threads") or {}).get("values") or []:
        out.extend((thread.get("stacktrace") or {}).get("frames") or [])
    return out


def init_sentry(dsn: str | None, environment: str, traces_sample_rate: float) -> bool:
    if not dsn:
        return False
    import sentry_sdk

    sentry_sdk.init(
        dsn=dsn,
        environment=environment,
        data_collection=DATA_COLLECTION,  # type: ignore[arg-type]
        max_request_body_size="never",
        traces_sample_rate=traces_sample_rate,
        before_send=scrub,  # type: ignore[arg-type]
    )
    return True
