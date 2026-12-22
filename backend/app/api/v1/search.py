"""Typeahead search shared by /mp-routes and /locations: the only listing the pages use (owner
ruling 2026-12-22, "keep only what the pages need")."""

from fastapi import HTTPException

SEARCH_MIN_LENGTH = 2
SEARCH_MAX_LENGTH = 100
SEARCH_MAX_LIMIT = 20


def contains_pattern(term: str) -> str:
    """An ILIKE pattern matching `term` literally: % and _ in the input are text, not wildcards.
    Callers pass a backslash as the ILIKE escape character."""
    escaped = term.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def search_term(raw: str) -> str:
    """The term as matched: stripped, and held to the minimum length after stripping (the query
    parameter's own check counts surrounding spaces)."""
    term = raw.strip()
    if len(term) < SEARCH_MIN_LENGTH:
        raise HTTPException(status_code=422, detail=f"search needs at least {SEARCH_MIN_LENGTH} characters")
    return term
