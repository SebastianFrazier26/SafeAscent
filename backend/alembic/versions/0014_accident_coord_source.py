"""accidents.coord_source: where an AAC point that Google geocoded now comes from (rule r3o).

Owner ruling 2026-12-22: Google-geocoded points are replaced by open sources where one exists, and
the rest stay, labelled google_fallback, so training can leave them out. NULL means the row's point
was never Google's (source coordinates, an R3 or owner move) or it has none.

Both clean views gain the column at the end. CREATE OR REPLACE may only append, so the Phase 3
column order of 0006 is unchanged and accident_conditions (on accidents_clean_daily) keeps working.
Forward-only: a view cannot drop a column without rebuilding accident_conditions, so rollback is a
pre-0014 snapshot branch.

Written on main at 0013 (2026-12-22) while 0014_multi_fatal_severity and 0015_story_death_tags
(open PRs) also replace accidents_clean. Whichever merges second re-points down_revision and
rebuilds its view on the other's column list (coord_source stays last); CREATE OR REPLACE refuses
a list that drops their columns, so a missed rebase fails loudly instead of losing them.
"""

from alembic import op

revision = "0014_accident_coord_source"
down_revision = "0013_drop_legacy_weather"
branch_labels = None
depends_on = None

# Must equal open_points.COORD_SOURCES; test_migration_0014 pins the pair. A literal, not an
# import: a migration must not change when app code does.
COORD_SOURCES = ("catalog", "gnis", "mp_area", "nominatim", "google_fallback")

# 0006's column list and WHERE, verbatim, plus coord_source last.
CLEAN_COLUMNS = (
    "accident_id, source, source_id, date, year, date_precision, year_source, year_lo, year_hi, state, country, "
    "mountain, route, latitude, longitude, coordinates, elevation_meters, geocode_precision, accident_type, activity, "
    "activity_class, inclusion_flag, injury_severity, severity_scale, incident_group_id, mp_route_id, "
    "exp_years_climbing, exp_stated_level, exp_first_season, guided, source_url, "
    "coalesce(geocode_precision IN ('exact', 'crag', 'area', 'park_centroid'), false) AS point_trusted, "
    "coord_source"
)
CLEAN_WHERE = (
    "WHERE is_canonical AND activity_class IN ('climbing', 'climbing_approach') "
    "AND (country = 'US' OR country IS NULL) AND excluded_reason IS NULL"
)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("ALTER TABLE accidents ADD COLUMN coord_source text")
    allowed = ", ".join(f"'{s}'" for s in COORD_SOURCES)
    op.create_check_constraint(
        "accidents_coord_source_check", "accidents", f"coord_source IS NULL OR coord_source IN ({allowed})"
    )
    op.execute(f"CREATE OR REPLACE VIEW accidents_clean AS SELECT {CLEAN_COLUMNS} FROM accidents {CLEAN_WHERE}")
    op.execute("CREATE OR REPLACE VIEW accidents_clean_daily AS SELECT * FROM accidents_clean WHERE date_precision = 'day'")


def downgrade() -> None:
    raise NotImplementedError(
        "0014 is forward-only: dropping coord_source from the clean views means rebuilding accident_conditions; "
        "roll back to a pre-0014 snapshot branch"
    )
