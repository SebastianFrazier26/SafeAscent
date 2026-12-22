"""Weather archive (owner ruling 2026-12-22): every complete ERA5 year a normals run uses is kept, one row per
(bucket, series zone, year) with one REAL array per daily variable, so normals are recomputed from stored data and
a yearly top-up buys only the year(s) missing from the window. In schema internal: never served, app has no access.

Numbered after the highest revision claimed on any branch (0020, #73), but chained right after 0015 and before 0011
(main session, 2026-12-22): it needs only 0004's schema internal and 0007's tables, and the weather run must not wait
for 0011-0013 (Stages E2-G). 0011's down_revision names it.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0021_weather_archive"
down_revision = "0015_story_death_tags"
branch_labels = None
depends_on = None

ARRAYS = ("tmax", "tmin", "precip_mm", "snowfall_cm", "wind_max_ms", "gust_max_ms")
DAYS_IN_YEAR = "CASE WHEN (year % 4 = 0 AND year % 100 <> 0) OR year % 400 = 0 THEN 366 ELSE 365 END"
DAYS_CHECK = " AND ".join(f"array_ndims({a}) = 1 AND array_lower({a}, 1) = 1 AND cardinality({a}) = {DAYS_IN_YEAR}"
                          for a in ARRAYS)


def upgrade() -> None:
    op.create_table(
        "weather_archive",
        sa.Column("grid_bucket", sa.Integer(), nullable=False),
        sa.Column("tz", sa.Text(), nullable=False),
        sa.Column("year", sa.SmallInteger(), nullable=False),
        *(sa.Column(a, postgresql.ARRAY(sa.REAL()), nullable=False) for a in ARRAYS),
        sa.Column("ref_elevation_m", sa.REAL(), nullable=True),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.PrimaryKeyConstraint("grid_bucket", "tz", "year"),
        sa.CheckConstraint("tz <> ''", name="weather_archive_tz_check"),
        sa.CheckConstraint("year BETWEEN 1940 AND 2200", name="weather_archive_year_check"),
        sa.CheckConstraint("origin IN ('bought', 'derived')", name="weather_archive_origin_check"),
        sa.CheckConstraint(DAYS_CHECK, name="weather_archive_days_check"),
        schema="internal",
    )


def downgrade() -> None:
    n = op.get_bind().exec_driver_sql("SELECT count(*) FROM internal.weather_archive").scalar_one()
    if n:
        raise RuntimeError(f"refusing to downgrade 0021: internal.weather_archive has {n} rows (paid ERA5 data)")
    op.drop_table("weather_archive", schema="internal")
