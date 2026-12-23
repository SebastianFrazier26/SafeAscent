"""accidents.coord_source: where an AAC point that Google geocoded now comes from (rule r3o).

Owner ruling 2026-12-22: Google-geocoded points are replaced by open sources where one exists, and
the rest stay, labelled google_fallback, so training can leave them out. NULL means the row's point
was never Google's (source coordinates, an R3 or owner move) or it has none.

Both clean views gain the column at the end. CREATE OR REPLACE may only append, so every earlier
column keeps its place and accident_conditions (on accidents_clean_daily) keeps working.
Forward-only: a view cannot drop a column without rebuilding accident_conditions, so rollback is a
pre-0020 snapshot branch.

Numbering (assigned centrally, 2026-12-22; re-chained 2026-12-23, revision id unchanged): 0015 ->
0016 trigram -> 0017 map_hidden_routes -> this one -> 0019_accident_date_confidence -> 0021 weather
archive -> 0011 -> 0012 -> 0013 -> 0018 route_daily_scores. It runs before 0019 because 0019 must
then be rebuilt on this revision's view, not the other way round. The views this recreates are accidents_clean and
accidents_clean_daily, on whichever column list the chain left: 0006's, or 0014's (death_count,
severity_level, with 0015's death_count once internal.story_death_tags exists). Any other column
found on accidents_clean (0019 or a later revision adding one) stops the upgrade: this revision
must then be rebuilt on that list rather than drop it.
"""

from alembic import op

revision = "0020_accident_coord_source"
down_revision = "0017_map_hidden_routes"
branch_labels = None
depends_on = None

# Must equal open_points.COORD_SOURCES; test_repair_open_points pins the pair. Literals, not
# imports: a migration must not change when app code (or another migration) does.
COORD_SOURCES = ("catalog", "gnis", "mp_area", "nominatim", "google_fallback")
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
NAMES_0006 = (
    "accident_id", "source", "source_id", "date", "year", "date_precision", "year_source", "year_lo", "year_hi",
    "state", "country", "mountain", "route", "latitude", "longitude", "coordinates", "elevation_meters",
    "geocode_precision", "accident_type", "activity", "activity_class", "inclusion_flag", "injury_severity",
    "severity_scale", "incident_group_id", "mp_route_id", "exp_years_climbing", "exp_stated_level",
    "exp_first_season", "guided", "source_url", "point_trusted",
)
NAMES_0014 = (*NAMES_0006, "death_count", "severity_level")
WHERE_0006 = (
    "WHERE is_canonical AND activity_class IN ('climbing', 'climbing_approach') "
    "AND (country = 'US' OR country IS NULL) AND excluded_reason IS NULL"
)

# 0014/0015's death_count and severity_level, verbatim from those revisions (2026-12-22 heads).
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


def clean_view_sql(existing: tuple[str, ...], story_tags: bool) -> str:
    """accidents_clean as the chain left it, plus coord_source last."""
    if existing == NAMES_0006:
        return f"CREATE OR REPLACE VIEW accidents_clean AS SELECT {COLUMNS_0006}, coord_source FROM accidents {WHERE_0006}"
    if existing == NAMES_0014:
        deaths = DEATHS_0015 if story_tags else DEATHS_0014
        return (
            f"CREATE OR REPLACE VIEW accidents_clean AS SELECT {COLUMNS_0006}, d.death_count, "
            f"CASE WHEN d.death_count >= {MULTI_FATAL_MIN_DEATHS} THEN '{MULTI_FATAL_LEVEL}' "
            "WHEN d.death_count >= 1 THEN 'fatal' ELSE nullif(lower(trim(injury_severity)), '') END AS severity_level, "
            "accidents.coord_source "
            f"FROM accidents CROSS JOIN LATERAL (SELECT ({deaths})::integer AS death_count) d {WHERE_0006}"
        )
    raise RuntimeError(
        f"0020 knows accidents_clean only at 0006 or 0014/0015; found extra columns "
        f"{[c for c in existing if c not in NAMES_0014]}: rebuild this revision on that list"
    )


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    bind = op.get_bind()
    existing = tuple(
        r[0] for r in bind.exec_driver_sql(
            "SELECT column_name::text FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'accidents_clean' ORDER BY ordinal_position"
        )
    )
    story_tags = bind.exec_driver_sql("SELECT to_regclass('internal.story_death_tags') IS NOT NULL").scalar_one()
    view = clean_view_sql(existing, bool(story_tags))
    op.execute("ALTER TABLE accidents ADD COLUMN coord_source text")
    allowed = ", ".join(f"'{s}'" for s in COORD_SOURCES)
    op.create_check_constraint(
        "accidents_coord_source_check", "accidents", f"coord_source IS NULL OR coord_source IN ({allowed})"
    )
    op.execute(view)
    op.execute("CREATE OR REPLACE VIEW accidents_clean_daily AS SELECT * FROM accidents_clean WHERE date_precision = 'day'")


def downgrade() -> None:
    raise NotImplementedError(
        "0020 is forward-only: dropping coord_source from the clean views means rebuilding accident_conditions; "
        "roll back to a pre-0020 snapshot branch"
    )
