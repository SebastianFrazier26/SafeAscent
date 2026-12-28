"""Weather archive (owner ruling 2026-12-22): every complete ERA5 year a normals run uses is kept, one row per
(bucket, series zone, year) with one REAL array per daily variable, so normals are recomputed from stored data and
a yearly top-up buys only the year(s) missing from the window. In schema internal: never served, app has no access.

Numbered after the highest revision claimed on any branch (0020, #73), and chained before 0011 (main session,
2026-12-22; re-chained 2026-12-23 to 0015 -> 0016 -> 0017 -> 0020 -> 0021 -> 0019 -> 0011): it needs only 0004's
schema internal and 0007's tables, and the weather run must not wait for 0011-0013 (Stages E2-G).
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0021_weather_archive"
down_revision = "0020_accident_coord_source"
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
    op.execute(PRUNE_ARCHIVED_YEAR)
    op.execute(PRUNE_STALE_CONDITIONS)
    for fn in FUNCTIONS:
        op.execute(f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC")


# Owner ruling 2026-12-22: the prune moves a non-incident series' complete ERA5 years older than the 3-year window into
# the archive and only then deletes them. ingest holds no DELETE on cell_daily_conditions from 0021 on: every delete
# goes through these two functions, and the first deletes an ERA5 year only when the archive row holds every one of
# its days with identical values, in the caller's transaction. SECURITY DEFINER (owned by migrator) rather than a
# grant, because a grant cannot say "only ERA5 rows already archived". The year guard keeps the readers' window
# (exposure seasons, Jan 1 of year-3 onward) out of reach whatever the caller passes.
_VERIFY_COLS = ", ".join(f"a.{c}" for c in ARRAYS)
_AGG_COLS = ", ".join(f"array_agg(c.{c} ORDER BY c.date)" for c in ARRAYS)
PRUNE_ARCHIVED_YEAR = f"""
CREATE FUNCTION internal.prune_archived_year(p_bucket integer, p_tz text, p_year integer) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  y0 date := make_date(p_year, 1, 1);
  y1 date := make_date(p_year + 1, 1, 1);
  n integer;
  same boolean;
BEGIN
  IF p_year >= extract(year FROM current_date)::integer - 3 THEN
    RAISE EXCEPTION 'prune_archived_year: % is inside the 3-year window', p_year USING ERRCODE = 'check_violation';
  END IF;
  -- Locked before the check, so no writer can change a row between the check and the delete.
  PERFORM 1 FROM public.cell_daily_conditions c
  WHERE c.grid_bucket = p_bucket AND c.tz = p_tz AND c.date >= y0 AND c.date < y1 FOR UPDATE;
  PERFORM 1 FROM internal.weather_archive a
  WHERE a.grid_bucket = p_bucket AND a.tz = p_tz AND a.year = p_year FOR UPDATE;
  SELECT count(*) INTO n FROM public.cell_daily_conditions c
  WHERE c.grid_bucket = p_bucket AND c.tz = p_tz AND c.record_kind = 'era5' AND c.date >= y0 AND c.date < y1;
  IF n <> y1 - y0 THEN
    RAISE EXCEPTION 'prune_archived_year: % % % holds % of % ERA5 days', p_bucket, p_tz, p_year, n, y1 - y0
      USING ERRCODE = 'check_violation';
  END IF;
  SELECT ({_VERIFY_COLS}) IS NOT DISTINCT FROM (SELECT ({_AGG_COLS}) FROM public.cell_daily_conditions c
          WHERE c.grid_bucket = p_bucket AND c.tz = p_tz AND c.record_kind = 'era5' AND c.date >= y0 AND c.date < y1)
  INTO same FROM internal.weather_archive a WHERE a.grid_bucket = p_bucket AND a.tz = p_tz AND a.year = p_year;
  IF same IS NOT TRUE THEN
    RAISE EXCEPTION 'prune_archived_year: % % % is not verified in the archive', p_bucket, p_tz, p_year
      USING ERRCODE = 'check_violation';
  END IF;
  DELETE FROM public.cell_daily_conditions c
  WHERE c.grid_bucket = p_bucket AND c.tz = p_tz AND c.record_kind = 'era5' AND c.date >= y0 AND c.date < y1;
  GET DIAGNOSTICS n = ROW_COUNT;
  RETURN n;
END $fn$
"""
PRUNE_STALE_CONDITIONS = """
CREATE FUNCTION internal.prune_stale_conditions(p_cutoff date) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  n integer;
  -- Clamped, as prune_archived_year refuses: a later cutoff never reaches into the 3-year window.
  cutoff date := least(p_cutoff, make_date(extract(year FROM current_date)::integer - 3, 1, 1));
BEGIN
  DELETE FROM public.cell_daily_conditions WHERE date < cutoff AND record_kind IN ('stopgap', 'forecast');
  GET DIAGNOSTICS n = ROW_COUNT;
  RETURN n;
END $fn$
"""
FUNCTIONS = ("internal.prune_archived_year(integer, text, integer)", "internal.prune_stale_conditions(date)")


def downgrade() -> None:
    n = op.get_bind().exec_driver_sql("SELECT count(*) FROM internal.weather_archive").scalar_one()
    if n:
        raise RuntimeError(f"refusing to downgrade 0021: internal.weather_archive has {n} rows (paid ERA5 data)")
    for fn in FUNCTIONS:
        op.execute(f"DROP FUNCTION {fn}")
    op.drop_table("weather_archive", schema="internal")
