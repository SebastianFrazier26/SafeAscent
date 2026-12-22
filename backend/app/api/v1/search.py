"""Typeahead search shared by /mp-routes and /locations: the only listing the pages use (owner
ruling 2026-12-22, "keep only what the pages need")."""

SEARCH_MIN_LENGTH = 2
SEARCH_MAX_LENGTH = 100
SEARCH_MAX_LIMIT = 20


def contains_pattern(term: str) -> str:
    """An ILIKE pattern matching `term` literally: % and _ in the input are text, not wildcards.
    Callers pass a backslash as the ILIKE escape character."""
    escaped = term.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"
