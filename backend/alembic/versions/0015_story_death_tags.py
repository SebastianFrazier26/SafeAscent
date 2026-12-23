"""internal.story_death_tags: owner-reviewed death counts for story records (owner ruling 2026-12-22:
"An agent reads the ~52 stories and tags those that clearly say two or more died"), and 0014's
death_count reads them.

0014 counts an accident's deaths from its park-service records only, since AAC and avalanche
records state deaths only in their narrative. A tag is the owner's reading of one such record: an
accident's death_count becomes the larger of its park-service count and the largest tag in its r5
group (the row's own tag when it is in no group). The larger, not the sum: a story and the
park-service records of one accident count the same people. No row in the table changes nothing.
Rows are written only by `python -m app.data.repair mf-tags-import` (decided_by 'owner').
"""

import sqlalchemy as sa
from alembic import op

revision = "0015_story_death_tags"
down_revision = "0014_multi_fatal_severity"
branch_labels = None
depends_on = None

# 0014's literals and view body, verbatim (a migration must not change when another one is
# edited); tests/test_migration_0015.py pins them to 0014.
MULTI_FATAL_LEVEL = "multi_fatal"
MULTI_FATAL_MIN_DEATHS = 2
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
TAGGED = (
    "CASE WHEN accidents.incident_group_id IS NULL "
    "THEN (SELECT t.deaths FROM internal.story_death_tags t WHERE t.accident_id = accidents.accident_id) "
    "ELSE (SELECT max(t.deaths) FROM internal.story_death_tags t JOIN accidents m ON m.accident_id = t.accident_id "
    "WHERE m.incident_group_id = accidents.incident_group_id) END"
)
# greatest() skips NULLs, so an untagged accident keeps 0014's count exactly.
DEATHS_0015 = f"greatest({DEATHS_0014}, {TAGGED})"


def _clean_view(deaths: str) -> str:
    return (
        f"CREATE OR REPLACE VIEW accidents_clean AS SELECT {COLUMNS_0006}, d.death_count, "
        f"CASE WHEN d.death_count >= {MULTI_FATAL_MIN_DEATHS} THEN '{MULTI_FATAL_LEVEL}' "
        "WHEN d.death_count >= 1 THEN 'fatal' ELSE nullif(lower(trim(injury_severity)), '') END AS severity_level "
        f"FROM accidents CROSS JOIN LATERAL (SELECT ({deaths})::integer AS death_count) d {WHERE_0006}"
    )


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "story_death_tags",
        sa.Column("accident_id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("deaths", sa.SmallInteger(), nullable=False),
        sa.Column("decided_by", sa.Text(), nullable=False),
        sa.Column("rule_version", sa.Text(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(f"deaths >= {MULTI_FATAL_MIN_DEATHS}", name="story_death_tags_deaths_check"),
        sa.CheckConstraint("decided_by = 'owner'", name="story_death_tags_by_check"),
        schema="internal",
    )
    # Same columns as 0014, only death_count's expression changes, so CREATE OR REPLACE keeps the
    # grants and accident_conditions; accidents_clean_daily selects * and needs no replace.
    op.execute(_clean_view(DEATHS_0015))


def downgrade() -> None:
    n = op.get_bind().exec_driver_sql("SELECT count(*) FROM internal.story_death_tags").scalar_one()
    if n:
        raise RuntimeError(f"refusing to downgrade 0015: internal.story_death_tags has {n} owner rows")
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(_clean_view(DEATHS_0014))
    op.drop_table("story_death_tags", schema="internal")
