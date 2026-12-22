"""Trigram GIN indexes on mp_routes.name and mp_locations.name, so the typeahead's
`name ILIKE '%term%'` stops scanning every row (perf audit 2026-12-21).

Plain CREATE INDEX, not CONCURRENTLY: it runs in alembic's transaction, and its SHARE lock blocks
only writes, which these tables take from scrape loads, never from the API. A term shorter than
three characters has no trigram, so a 2-character search still scans.
"""

from alembic import op

revision = "0015_search_trgm_indexes"
down_revision = "0014_multi_fatal_severity"
branch_labels = None
depends_on = None

INDEXES = (
    ("mp_routes_name_trgm", "mp_routes"),
    ("mp_locations_name_trgm", "mp_locations"),
)


def _ensure_pg_trgm() -> None:
    bind = op.get_bind()
    if bind.exec_driver_sql("SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm'").first():
        return
    if not bind.exec_driver_sql("SELECT has_database_privilege(current_user, current_database(), 'CREATE')").scalar():
        raise RuntimeError("extension pg_trgm is missing: run backend/db/owner/extensions_search.sql as the owner first")
    op.execute("CREATE EXTENSION pg_trgm")


def upgrade() -> None:
    _ensure_pg_trgm()
    # Bounds the wait for a scrape load's lock; the build itself is not bounded by it.
    op.execute("SET LOCAL lock_timeout = '5s'")
    for name, table in INDEXES:
        op.execute(f"CREATE INDEX {name} ON public.{table} USING gin (name gin_trgm_ops)")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    for name, _table in INDEXES:
        op.execute(f"DROP INDEX public.{name}")
