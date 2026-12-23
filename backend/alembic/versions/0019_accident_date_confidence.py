"""accidents.date_confidence (owner rulings 2026-12-22): how a repaired AAC day was obtained.

'exact' and 'likely' are days found by the reviewed date lookups (repair step r2l, rule
r2-lookup-v1; "Count them, tagged 'likely' so the model can weight or drop them later").
'assumed_mid_month' marks a month row whose stored 15th stands in for the day once the lookups
are done (step r2m, rule r2-midmonth-v1); its date_precision stays 'month', so month-level
readers are unchanged and accidents_clean_daily (day precision only) keeps it out of the daily
weather series by default. NULL is every other row: a day the source itself gave, or no day.

accidents_clean and accidents_clean_daily gain the column at the end (CREATE OR REPLACE keeps the
grants and accident_conditions; test_migration_0019 pins it). The downgrade drops and rebuilds the
three views, which loses their grants: after a downgrade rerun grants_phase2.sql then
verify_roles_phase2.sql, and grants_phase3.sql then verify_roles_phase3.sql. The lookup's source URL is not stored: news URLs carry names.

Numbering is fixed by the main session; re-chained 2026-12-23 to run after 0021_weather_archive and
before 0011 (0015 -> 0016 -> 0017 -> 0020 -> 0021 -> 0019 -> 0011 -> 0012 -> 0013 -> 0018). When re-pointed, CLEAN_SELECT must become the view body the
previous head leaves (0014/0015 append death_count and severity_level) plus date_confidence:
upgrade() refuses, rather than drop columns, if the live view's columns are not EXPECTED_BEFORE.
Applied in an owner session, like every revision."""

import sqlalchemy as sa
from alembic import op

revision = "0019_accident_date_confidence"
# Re-chained 2026-12-23 after 0021 (0015 -> 0016 -> 0017 -> 0020 -> 0021 -> this -> 0011); CLEAN_SELECT rebuilt on 0020's view.
down_revision = "0021_weather_archive"
branch_labels = None
depends_on = None

CONFIDENCES = ("exact", "likely", "assumed_mid_month")

# 0006's literals, verbatim: a migration must not change when another one is edited.
TRUSTED_POINT_PRECISIONS = ("exact", "crag", "area", "park_centroid")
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
NAMES_0006 = (
    "accident_id", "source", "source_id", "date", "year", "date_precision", "year_source", "year_lo", "year_hi",
    "state", "country", "mountain", "route", "latitude", "longitude", "coordinates", "elevation_meters",
    "geocode_precision", "accident_type", "activity", "activity_class", "inclusion_flag", "injury_severity",
    "severity_scale", "incident_group_id", "mp_route_id", "exp_years_climbing", "exp_stated_level",
    "exp_first_season", "guided", "source_url", "point_trusted",
)
# Re-chain 2026-12-23: the view 0020 leaves (0014's death_count and severity_level, 0015's tagged deaths,
# then coord_source), verbatim from 0014/0015/0020 so this revision does not change when they are edited.
EXPECTED_BEFORE = (*NAMES_0006, "death_count", "severity_level", "coord_source")
MULTI_FATAL_LEVEL = "multi_fatal"
MULTI_FATAL_MIN_DEATHS = 2


def _is_nps(source: str) -> str:
    key = f"lower(trim({source}))"
    return f"({key} LIKE 'nps%' AND strpos({key}, 'avalanche') = 0)"


DEATHS_0014 = (
    "CASE WHEN accidents.incident_group_id IS NULL "
    f"THEN CASE WHEN {_is_nps('accidents.source')} THEN 1 END "
    "ELSE (SELECT nullif(count(DISTINCT coalesce(m.source_id, 'row:' || m.accident_id::text)) "
    f"FILTER (WHERE {_is_nps('m.source')}), 0) "
    "FROM accidents m WHERE m.incident_group_id = accidents.incident_group_id) END"
)
TAGGED_0015 = (
    "CASE WHEN accidents.incident_group_id IS NULL "
    "THEN (SELECT t.deaths FROM internal.story_death_tags t WHERE t.accident_id = accidents.accident_id) "
    "ELSE (SELECT max(t.deaths) FROM internal.story_death_tags t JOIN accidents m ON m.accident_id = t.accident_id "
    "WHERE m.incident_group_id = accidents.incident_group_id) END"
)
DEATHS_0015 = f"greatest({DEATHS_0014}, {TAGGED_0015})"


def _clean_select(extra: str) -> str:
    return (
        f"SELECT {COLUMNS_0006}, d.death_count, "
        f"CASE WHEN d.death_count >= {MULTI_FATAL_MIN_DEATHS} THEN '{MULTI_FATAL_LEVEL}' "
        "WHEN d.death_count >= 1 THEN 'fatal' ELSE nullif(lower(trim(injury_severity)), '') END AS severity_level, "
        f"accidents.coord_source{extra} "
        f"FROM accidents CROSS JOIN LATERAL (SELECT ({DEATHS_0015})::integer AS death_count) d {WHERE_0006}"
    )


CLEAN_SELECT_0020 = _clean_select("")
CLEAN_SELECT = _clean_select(", accidents.date_confidence")
DAILY_WHERE = "WHERE date_precision = 'day'"
# 0007's accident_conditions, verbatim: the downgrade must drop it to shrink the daily view.
INCIDENT_START_SQL = "1990-01-01"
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
    f"AND a.date >= DATE '{INCIDENT_START_SQL}'"
)


def _view_columns(view: str) -> tuple[str, ...]:
    rows = op.get_bind().execute(
        sa.text(
            "SELECT column_name::text FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = :v ORDER BY ordinal_position"
        ),
        {"v": view},
    )
    return tuple(r[0] for r in rows)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    found = _view_columns("accidents_clean")
    if found != EXPECTED_BEFORE:
        raise RuntimeError(
            "0019: accidents_clean is not the view this revision extends (re-pointed without updating "
            f"CLEAN_SELECT?); found columns {list(found)}"
        )
    allowed = ", ".join(f"'{c}'" for c in CONFIDENCES)
    op.add_column("accidents", sa.Column("date_confidence", sa.Text(), nullable=True))
    op.create_check_constraint(
        "accidents_date_confidence_check", "accidents", f"date_confidence IS NULL OR date_confidence IN ({allowed})"
    )
    # A mid-month tag is only meaningful on a month row at its stored 15th. No matching rule for a
    # found day: the repair writer changes one field per UPDATE, so r2l replacing a tag passes
    # through a row tagged 'exact' that is still a month row.
    op.create_check_constraint(
        "accidents_date_confidence_mid_month_check",
        "accidents",
        "date_confidence IS DISTINCT FROM 'assumed_mid_month' "
        "OR (date_precision = 'month' AND extract(day FROM date) = 15)",
    )
    op.execute(f"CREATE OR REPLACE VIEW accidents_clean AS {CLEAN_SELECT}")
    op.execute(f"CREATE OR REPLACE VIEW accidents_clean_daily AS SELECT * FROM accidents_clean {DAILY_WHERE}")


def downgrade() -> None:
    n = op.get_bind().exec_driver_sql("SELECT count(*) FROM accidents WHERE date_confidence IS NOT NULL").scalar_one()
    if n:
        raise RuntimeError(f"refusing to downgrade 0019: {n} accidents carry a date_confidence (r2l/r2m repairs)")
    op.execute("SET LOCAL lock_timeout = '5s'")
    # CREATE OR REPLACE cannot drop a column, and accident_conditions (0007) reads the daily view:
    # rebuild all three as 0020 left them. Dropping loses their grants (see the docstring).
    op.execute("DROP VIEW accident_conditions")
    op.execute("DROP VIEW accidents_clean_daily")
    op.execute("DROP VIEW accidents_clean")
    op.execute(f"CREATE VIEW accidents_clean AS {CLEAN_SELECT_0020}")
    op.execute(f"CREATE VIEW accidents_clean_daily AS SELECT * FROM accidents_clean {DAILY_WHERE}")
    op.execute(ACCIDENT_CONDITIONS_0007)
    op.drop_constraint("accidents_date_confidence_mid_month_check", "accidents", type_="check")
    op.drop_constraint("accidents_date_confidence_check", "accidents", type_="check")
    op.drop_column("accidents", "date_confidence")

