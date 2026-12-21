"""accidents_clean gains death_count and severity_level (owner ruling 2026-12-21: "One accident
with multiple deaths should be 1 accident with a MAX severity tag").

death_count is derived, not stored: the park-service source is a mortality dataset, one record
per decedent, so an accident's deaths are its group's park-service records (r5 groups same-day
records into one accident, r5-v4). A view keeps it right after every r5 rerun with no apply
step and no new ingest grant. NULL means no structured count: AAC and avalanche records state
deaths only in their narrative, which this does not read (owner question, 2026-12-21).

severity_level is 'multi_fatal' from MULTI_FATAL_MIN_DEATHS deaths, 'fatal' for one (a head
whose own report left severity blank, merged with a park-service death record), else
injury_severity, normalized. Both columns are appended, so CREATE OR REPLACE keeps the views' grants and dependants.
"""

from alembic import op

revision = "0014_multi_fatal_severity"
down_revision = "0013_drop_legacy_weather"
branch_labels = None
depends_on = None

# Literals, not imports (a migration must not change when app code does); tests/test_migration_0014.py
# pins them to app.ml.incidents and 0006.
MULTI_FATAL_LEVEL = "multi_fatal"
MULTI_FATAL_MIN_DEATHS = 2
TRUSTED_POINT_PRECISIONS = ("exact", "crag", "area", "park_centroid")

# 0006's column list, verbatim: CREATE OR REPLACE refuses unless the old columns come first, in order.
COLUMNS_0006 = (
    "accident_id, source, source_id, date, year, date_precision, year_source, year_lo, year_hi, state, country, "
    "mountain, route, latitude, longitude, coordinates, elevation_meters, geocode_precision, accident_type, activity, "
    "activity_class, inclusion_flag, injury_severity, severity_scale, incident_group_id, mp_route_id, "
    "exp_years_climbing, exp_stated_level, exp_first_season, guided, source_url, "
    "coalesce(geocode_precision IN ({}), false) AS point_trusted".format(
        ", ".join(f"'{p}'" for p in TRUSTED_POINT_PRECISIONS)
    )
)
WHERE_0006 = (
    "WHERE is_canonical AND activity_class IN ('climbing', 'climbing_approach') "
    "AND (country = 'US' OR country IS NULL) AND excluded_reason IS NULL"
)


def _is_nps(source: str) -> str:
    # sources.source_family's order: aac and avalanche are matched before nps.
    key = f"lower(trim({source}))"
    return f"({key} LIKE 'nps%' AND strpos({key}, 'avalanche') = 0)"


# Distinct source ids, so a record loaded twice is still one decedent; a record without an id
# counts by its row.
DEATHS = (
    "CASE WHEN accidents.incident_group_id IS NULL "
    f"THEN CASE WHEN {_is_nps('accidents.source')} THEN 1 END "
    "ELSE (SELECT nullif(count(DISTINCT coalesce(m.source_id, 'row:' || m.accident_id::text)) "
    f"FILTER (WHERE {_is_nps('m.source')}), 0) "
    "FROM accidents m WHERE m.incident_group_id = accidents.incident_group_id) END"
)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        f"CREATE OR REPLACE VIEW accidents_clean AS SELECT {COLUMNS_0006}, d.death_count, "
        f"CASE WHEN d.death_count >= {MULTI_FATAL_MIN_DEATHS} THEN '{MULTI_FATAL_LEVEL}' "
        "WHEN d.death_count >= 1 THEN 'fatal' ELSE nullif(lower(trim(injury_severity)), '') END AS severity_level "
        f"FROM accidents CROSS JOIN LATERAL (SELECT ({DEATHS})::integer AS death_count) d {WHERE_0006}"
    )
    op.execute("CREATE OR REPLACE VIEW accidents_clean_daily AS SELECT * FROM accidents_clean WHERE date_precision = 'day'")


def downgrade() -> None:
    # A view cannot lose columns in place. No CASCADE, as 0006; the recreated views lose their
    # grants, so grants_phase3.sql runs again after a downgrade.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("DROP VIEW accidents_clean_daily")
    op.execute("DROP VIEW accidents_clean")
    op.execute(f"CREATE VIEW accidents_clean AS SELECT {COLUMNS_0006} FROM accidents {WHERE_0006}")
    op.execute("CREATE VIEW accidents_clean_daily AS SELECT * FROM accidents_clean WHERE date_precision = 'day'")
