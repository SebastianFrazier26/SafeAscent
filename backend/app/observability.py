"""Sentry error tracking for the API (owner approval 2026-12-22: free plan, no personal data).

Off unless SENTRY_DSN is set. Two layers keep personal data out: the SDK's data_collection (3.x's
replacement for send_default_pii) is told to collect none of it, and a scrubber strips whatever an
integration attaches anyway. before_send sees error events only; traced requests are streamed spans
in 3.x (there is no transaction event and no before_send_transaction option in 3.1), so they pass
through before_send_span, which gets its own scrubber. Request IP addresses are also refused at
the Sentry project ("Prevent Storing of IP Addresses", DEPLOYMENT.md).

Owner ruling 2026-12-23: events also carry no server file paths and no command line, so frame
and span code paths are cut to the import-relative filename (the module keeps the dotted path), and
sys.argv is dropped from both (the argv integration's extra, a segment span's process.command_args)."""

from __future__ import annotations

import ntpath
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
    for frame in _frames(event):
        frame.pop("vars", None)
        _strip_frame_paths(frame)
    extra = event.get("extra")
    if isinstance(extra, dict):
        extra.pop("sys.argv", None)
    return event


def _strip_frame_paths(frame: dict[str, Any]) -> None:
    # The SDK falls back to the absolute path for filename when it can't place a file under its
    # module's package (scripts, __main__); ntpath handles both / and \ separators.
    filename = frame.get("filename")
    path = filename if isinstance(filename, str) else frame.get("abs_path")
    if not isinstance(path, str):
        frame.pop("abs_path", None)
        return
    path = _relative(path)
    if "filename" in frame:
        frame["filename"] = path
    frame["abs_path"] = path


# Span attributes that can carry who made the request, what they sent, or how the server was started.
_SPAN_ATTRIBUTE_PREFIXES = ("url.query", "http.request.header", "http.response.header", "http.request.body",
                            "user.", "user_agent.", "client.", "network.peer.", "db.query.parameter",
                            "db.operation.parameter", "process.command_args")
_SPAN_PATH_ATTRIBUTES = ("code.file.path", "code.filepath")


def scrub_span(span: dict[str, Any], _hint: Any = None) -> dict[str, Any]:
    attributes = span.get("attributes")
    if isinstance(attributes, dict):
        for key in [k for k in attributes if isinstance(k, str) and k.startswith(_SPAN_ATTRIBUTE_PREFIXES)]:
            del attributes[key]
        url = attributes.get("url.full")
        if isinstance(url, str):
            attributes["url.full"] = url.split("?", 1)[0]
        for key in _SPAN_PATH_ATTRIBUTES:
            path = attributes.get(key)
            if isinstance(path, str):
                attributes[key] = _relative(path)
    return span


def _relative(path: str) -> str:
    return ntpath.basename(path) if ntpath.isabs(path) else path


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
        before_send_span=scrub_span,  # type: ignore[arg-type]
    )
    return True
