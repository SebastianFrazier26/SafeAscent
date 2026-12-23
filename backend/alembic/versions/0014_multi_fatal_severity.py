"""accidents_clean gains death_count and severity_level (owner ruling 2026-12-21: "One accident
with multiple deaths should be 1 accident with a MAX severity tag").

death_count is derived, not stored: the park-service source is a mortality dataset, one record
per decedent, so an accident's deaths are its group's park-service records (r5 groups same-day
records into one accident, r5-v4). A view keeps it right after every r5 rerun with no apply
step and no new ingest grant. NULL means no structured count: AAC and avalanche records state
deaths only in their narrative, which this does not read (owner question, 2026-12-21).

severity_level is 'multi_fatal' from MULTI_FATAL_MIN_DEATHS deaths, 'fatal' for one (a head
whose own report left severity blank, merged with a park-service death record), else
injury_severity, normalized. Both columns are appended, so CREATE OR REPLACE keeps the views' grants and
dependants: accident_conditions (0007) reads accidents_clean_daily and survives the in-place replace.
"""

from alembic import op

revision = "0014_multi_fatal_severity"
down_revision = "0010s_supplemental_catalog"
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


# 0007's view, verbatim (INCIDENT_START_SQL inlined): downgrade has to drop it to drop
# accidents_clean_daily, then rebuild it. tests/test_migration_0014.py pins the rebuilt definition
# to 0007's.
ACCIDENT_CONDITIONS_0007 = (
    "CREATE VIEW accident_conditions AS "
    "SELECT a.accident_id, o.day_offset, c.grid_bucket, c.tz, c.date, c.tmax, c.tmin, c.precip_mm, c.snowfall_cm, "
    "c.wind_max_ms, c.gust_max_ms, c.freeze_thaw, c.record_kind, c.is_forecast "
    "FROM accidents_clean_daily a JOIN accidents t ON t.accident_id = a.accident_id "
    "CROSS JOIN generate_series(-6, 0) AS o(day_offset) "
    "JOIN cell_daily_conditions c ON c.grid_bucket = grid_bucket_key(a.latitude, a.longitude) "
    "AND c.tz = t.tz AND c.date = a.date + o.day_offset "
    "WHERE a.point_trusted AND a.latitude IS NOT NULL AND a.longitude IS NOT NULL "
    "AND a.year_lo IS NOT DISTINCT FROM a.year_hi "
    "AND a.date >= DATE '1990-01-01'"
)
VIEWS = ("accidents_clean", "accidents_clean_daily", "accident_conditions")

# Every non-owner grant on the three views, as GRANT statements. Recreated views get only
# migrator's default privileges (app, analyst); ingest's (grants_phase2.sql) and trainer's
# (grants_phase3.sql) would be lost, so they are copied back rather than left to a manual rerun.
# Column-level grants (attacl) are not copied: none exist on these views (grants_phase2/3.sql).
SAVED_GRANTS = (
    "SELECT 'GRANT ' || a.privilege_type || ' ON public.' || quote_ident(c.relname) || ' TO ' || "
    "CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE quote_ident(r.rolname) END || "
    "CASE WHEN a.is_grantable THEN ' WITH GRANT OPTION' ELSE '' END "
    "FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) a LEFT JOIN pg_roles r ON r.oid = a.grantee "
    "WHERE c.relnamespace = 'public'::regnamespace AND c.relname IN ({}) AND a.grantee <> c.relowner "
    "ORDER BY 1"
).format(", ".join(f"'{v}'" for v in VIEWS))


def downgrade() -> None:
    # A view cannot lose columns in place. No CASCADE, as 0006: an unknown dependant fails the
    # downgrade instead of vanishing.
    op.execute("SET LOCAL lock_timeout = '5s'")
    grants = list(op.get_bind().exec_driver_sql(SAVED_GRANTS).scalars())
    op.execute("DROP VIEW accident_conditions")
    op.execute("DROP VIEW accidents_clean_daily")
    op.execute("DROP VIEW accidents_clean")
    op.execute(f"CREATE VIEW accidents_clean AS SELECT {COLUMNS_0006} FROM accidents {WHERE_0006}")
    op.execute("CREATE VIEW accidents_clean_daily AS SELECT * FROM accidents_clean WHERE date_precision = 'day'")
    op.execute(ACCIDENT_CONDITIONS_0007)
    for grant in grants:
        op.execute(grant)
