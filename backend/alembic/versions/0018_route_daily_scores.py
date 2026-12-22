"""Daily scores (spec 2026-12-22, rev 2 after the owner's rules ruling): the nightly run registry and its
per-route day rows, the weekly compression of those rows (kept for years), the fitted conditions model
(versioned factors estimated from accident days against control days; nothing hand-set), all in schema
model, and the forecast-only weather fields in a small rolling public table. RR, type group and confidence are
not copied into the day rows: they are the run's version's model.route_scores row for the day's month.

Numbering is fixed by the main session: 0014 (#53 multi-fatal) -> 0015 story_death_tags -> 0016 trigram search
indexes -> 0017 map_hidden_routes -> 0018 this. Expected down_revision: "0017_map_hidden_routes". None of
those is merged yet, so it points at main's head 0013 until they are; re-point it when they land. Applied
in an owner session, like every revision."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0018_route_daily_scores"
# Re-point to "0017_map_hidden_routes" once 0014-0017 are merged.
down_revision = "0013_drop_legacy_weather"
branch_labels = None
depends_on = None

RUN_STATUSES = "('running', 'published', 'failed', 'superseded')"
CM_SOURCES = "('rules', 'disabled', 'no_forecast', 'no_model')"
MODEL_STATUSES = "('candidate', 'active', 'retired', 'rejected')"
FAMILIES = "('rock_family', 'mountain')"
# NaN sorts above every number in Postgres, so "< 'Infinity'" refuses NaN as well as +inf.
FINITE = " AND ".join(f"({c} > '-Infinity'::float4 AND {c} < 'Infinity'::float4)"
                      for c in ("cm", "cm_lo", "cm_hi", "percentile", "pct_q05", "pct_q95"))


# Least privilege below the table grant (review of #71): scorer needs INSERT/UPDATE on cell_daily_conditions for
# forecast and stopgap rows, but must never write or change an ERA5 row (paid, irreplaceable). The upsert's
# precedence WHERE already never updates an ERA5 row; this makes that a database rule for the role. A trigger
# rather than row-level security: RLS would need a policy for every role that touches this table (ingest,
# trainer, app, analyst) and risks a silent empty read, while the trigger only ever refuses scorer.
SCORER_GUARD = """
CREATE FUNCTION public.cell_daily_conditions_scorer_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF current_user = 'scorer' THEN
    IF NEW.record_kind NOT IN ('forecast', 'stopgap') OR NEW.source <> 'open_meteo_forecast' THEN
      RAISE EXCEPTION 'scorer may write only forecast and stopgap rows' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'UPDATE' AND OLD.record_kind = 'era5' THEN
      RAISE EXCEPTION 'scorer may not change an ERA5 row' USING ERRCODE = 'insufficient_privilege';
    END IF;
  END IF;
  RETURN NEW;
END $$
"""
SCORER_GUARD_TRIGGER = (
    "CREATE TRIGGER cell_daily_conditions_scorer_guard BEFORE INSERT OR UPDATE ON public.cell_daily_conditions "
    "FOR EACH ROW EXECUTE FUNCTION public.cell_daily_conditions_scorer_guard()")


def upgrade() -> None:
    # Creating a trigger takes a SHARE ROW EXCLUSIVE lock on the big table; bound the wait, as 0005-0007 do.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(SCORER_GUARD)
    op.execute(SCORER_GUARD_TRIGGER)
    op.create_table(
        "daily_runs",
        sa.Column("run_id", sa.Integer(), sa.Identity(always=True), primary_key=True),
        sa.Column("run_date", sa.Date(), nullable=False),
        sa.Column("model_version", sa.Text(), sa.ForeignKey("model.registry.version", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("rules_version", sa.Text(), nullable=False),
        sa.Column("cm_enabled", sa.Boolean(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cells_total", sa.Integer(), nullable=True),
        sa.Column("cells_ok", sa.Integer(), nullable=True),
        sa.Column("cells_failed", sa.Integer(), nullable=True),
        sa.Column("rows_written", sa.Integer(), nullable=True),
        sa.Column("units_spent", sa.Double(), server_default=sa.text("0"), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        # Which Open-Meteo host the run used (owner Q9: free tier first, paid fallback); the caps sum per tier.
        sa.Column("tier", sa.Text(), nullable=True),
        sa.CheckConstraint(f"status IN {RUN_STATUSES}", name="daily_runs_status_check"),
        sa.CheckConstraint("tier IS NULL OR tier IN ('free', 'paid')", name="daily_runs_tier_check"),
        sa.CheckConstraint("units_spent >= 0", name="daily_runs_units_check"),
        sa.CheckConstraint("(status = 'running') = (finished_at IS NULL)", name="daily_runs_finished_check"),
        schema="model",
    )
    op.create_index("ux_daily_runs_one_published", "daily_runs", ["model_version", "run_date"], unique=True,
                    schema="model", postgresql_where=sa.text("status = 'published'"))
    real = sa.REAL()
    op.create_table(
        "route_daily_scores",
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("model.daily_runs.run_id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("score_date", sa.Date(), nullable=False),
        sa.Column("route_id", sa.BigInteger(), sa.ForeignKey("canonical_routes.route_id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("lead_day", sa.SmallInteger(), nullable=False),
        sa.Column("cm", real, nullable=False),
        sa.Column("cm_lo", real, nullable=False),
        sa.Column("cm_hi", real, nullable=False),
        sa.Column("cm_source", sa.Text(), nullable=False),
        sa.Column("rule_mask", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("percentile", real, nullable=False),
        sa.Column("pct_q05", real, nullable=False),
        sa.Column("pct_q95", real, nullable=False),
        sa.PrimaryKeyConstraint("run_id", "score_date", "route_id"),
        sa.CheckConstraint("lead_day BETWEEN 0 AND 6", name="route_daily_scores_lead_check"),
        sa.CheckConstraint(f"cm_source IN {CM_SOURCES}", name="route_daily_scores_cm_source_check"),
        sa.CheckConstraint("1 <= cm_lo AND cm_lo <= cm AND cm <= cm_hi", name="route_daily_scores_cm_order_check"),
        sa.CheckConstraint("cm_source = 'rules' OR (cm = 1 AND cm_lo = 1 AND cm_hi = 1 AND rule_mask = 0)",
                           name="route_daily_scores_cm_one_check"),
        sa.CheckConstraint("0 <= pct_q05 AND pct_q05 <= percentile AND percentile <= pct_q95 AND pct_q95 <= 100",
                           name="route_daily_scores_pct_order_check"),
        sa.CheckConstraint(FINITE, name="route_daily_scores_finite_check"),
        schema="model",
    )
    op.create_table(
        "condition_models",
        sa.Column("version", sa.Text(), primary_key=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("fitted_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("data_hash", sa.Text(), nullable=False),
        sa.Column("n_cases", sa.Integer(), nullable=False),
        sa.Column("n_cases_likely", sa.Integer(), nullable=False),
        sa.Column("likely_weight", sa.Double(), nullable=False),
        sa.Column("alpha", sa.Double(), nullable=False),
        sa.Column("min_exposed_cases", sa.Integer(), nullable=False),
        sa.Column("definitions", postgresql.JSONB(), nullable=False),
        sa.Column("validation", postgresql.JSONB(), nullable=False),
        # Owner ruling 2026-12-22: the cap is taken from the data per family (the largest combined multiplier
        # seen on an accident day), 3.0 only the hard upper bound; 1 when nothing is adopted.
        sa.Column("cm_cap_rock_family", sa.Double(), server_default=sa.text("1"), nullable=False),
        sa.Column("cm_cap_mountain", sa.Double(), server_default=sa.text("1"), nullable=False),
        sa.CheckConstraint(f"status IN {MODEL_STATUSES}", name="condition_models_status_check"),
        # The weather confidence word's own width cut-points on cm_hi / cm_lo, calibrated on held-out data (spec
        # §2.1). NULL = not yet calibrated: the weather component is then shown but left out of the word.
        sa.Column("weather_conf_high", sa.Double(), nullable=True),
        sa.Column("weather_conf_medium", sa.Double(), nullable=True),
        sa.CheckConstraint("cm_cap_rock_family BETWEEN 1 AND 3 AND cm_cap_mountain BETWEEN 1 AND 3",
                           name="condition_models_cap_check"),
        sa.CheckConstraint("(weather_conf_high IS NULL OR weather_conf_high >= 1) AND "
                           "(weather_conf_medium IS NULL OR weather_conf_medium >= 1) AND "
                           "(weather_conf_high IS NULL OR weather_conf_medium IS NULL "
                           "OR weather_conf_high <= weather_conf_medium)",
                           name="condition_models_weather_conf_check"),
        sa.CheckConstraint("likely_weight >= 0 AND likely_weight <= 1", name="condition_models_weight_check"),
        sa.CheckConstraint("(status = 'active') = (activated_at IS NOT NULL) OR status = 'retired'",
                           name="condition_models_activated_check"),
        schema="model",
    )
    op.create_index("ux_condition_models_one_active", "condition_models", [sa.text("(true)")], unique=True,
                    schema="model", postgresql_where=sa.text("status = 'active'"))
    dbl = sa.Double()
    op.create_table(
        "condition_factors",
        sa.Column("version", sa.Text(), sa.ForeignKey("model.condition_models.version", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("factor", sa.Text(), nullable=False),
        sa.Column("family", sa.Text(), nullable=False),
        sa.Column("beta", dbl, nullable=True),
        sa.Column("se", dbl, nullable=True),
        sa.Column("rr", dbl, nullable=True),
        sa.Column("ci_lo", dbl, nullable=True),
        sa.Column("ci_hi", dbl, nullable=True),
        sa.Column("p_value", dbl, nullable=True),
        sa.Column("p_holm", dbl, nullable=True),
        sa.Column("beta_exact_only", dbl, nullable=True),
        sa.Column("n_strata", sa.Integer(), nullable=False),
        sa.Column("n_exposed_cases", sa.Integer(), nullable=False),
        sa.Column("adopted", sa.Boolean(), nullable=False),
        sa.Column("multiplier", dbl, nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("version", "factor", "family"),
        sa.CheckConstraint(f"family IN {FAMILIES}", name="condition_factors_family_check"),
        # Rules only raise risk (owner Q4) and the product is capped at 3 (Q11): an adopted factor carries a
        # fitted multiplier above 1 and at most 3; a factor that is not adopted carries none.
        sa.CheckConstraint("adopted = (multiplier IS NOT NULL)", name="condition_factors_multiplier_flag_check"),
        sa.CheckConstraint("multiplier IS NULL OR (multiplier > 1 AND multiplier <= 3)",
                           name="condition_factors_multiplier_check"),
        sa.CheckConstraint("NOT adopted OR (rr > 1 AND ci_lo > 1)", name="condition_factors_adopted_check"),
        schema="model",
    )
    op.create_table(
        "route_weekly_scores",
        sa.Column("week_start", sa.Date(), nullable=False),
        sa.Column("route_id", sa.BigInteger(), sa.ForeignKey("canonical_routes.route_id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("model_version", sa.Text(), sa.ForeignKey("model.registry.version", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("n_days", sa.SmallInteger(), nullable=False),
        sa.Column("percentile", real, nullable=False),
        sa.Column("pct_q05", real, nullable=False),
        sa.Column("pct_q95", real, nullable=False),
        sa.Column("cm_mean", real, nullable=False),
        sa.Column("cm_max", real, nullable=False),
        sa.Column("rule_mask", sa.SmallInteger(), nullable=False),
        sa.PrimaryKeyConstraint("week_start", "route_id", "model_version"),
        sa.CheckConstraint("extract(isodow FROM week_start) = 1", name="route_weekly_scores_monday_check"),
        sa.CheckConstraint("n_days BETWEEN 1 AND 7", name="route_weekly_scores_days_check"),
        sa.CheckConstraint("0 <= pct_q05 AND pct_q05 <= percentile AND percentile <= pct_q95 AND pct_q95 <= 100",
                           name="route_weekly_scores_pct_order_check"),
        sa.CheckConstraint("1 <= cm_mean AND cm_mean <= cm_max AND cm_max <= 3", name="route_weekly_scores_cm_check"),
        schema="model",
    )
    op.create_table(
        "forecast_cell_extras",
        sa.Column("grid_bucket", sa.Integer(), nullable=False),
        sa.Column("tz", sa.Text(), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("rain_mm", sa.REAL(), nullable=True),
        sa.Column("weather_code", sa.SmallInteger(), nullable=True),
        sa.Column("precip_prob_max", sa.SmallInteger(), nullable=True),
        # The forecast model's grid elevation for the cell, which the lapse-rate adjustment (owner Q8) starts from.
        sa.Column("elevation_m", sa.REAL(), nullable=True),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("grid_bucket", "tz", "date"),
        sa.CheckConstraint("tz <> ''", name="forecast_cell_extras_tz_check"),
        sa.CheckConstraint("rain_mm IS NULL OR (rain_mm >= 0 AND rain_mm <= 500)", name="forecast_cell_extras_rain_check"),
        sa.CheckConstraint("weather_code IS NULL OR weather_code BETWEEN 0 AND 99",
                           name="forecast_cell_extras_code_check"),
        sa.CheckConstraint("precip_prob_max IS NULL OR precip_prob_max BETWEEN 0 AND 100",
                           name="forecast_cell_extras_prob_check"),
    )


def downgrade() -> None:
    # Weekly scores are the long-term record (owner Q6, kept for years) and cannot be recomputed once the
    # daily rows behind them are pruned, so a downgrade refuses while any exist.
    n = op.get_bind().exec_driver_sql("SELECT count(*) FROM model.route_weekly_scores").scalar_one()
    if n:
        raise RuntimeError(f"refusing to downgrade 0018: model.route_weekly_scores has {n} rows")
    op.drop_table("forecast_cell_extras")
    op.execute("DROP TRIGGER cell_daily_conditions_scorer_guard ON public.cell_daily_conditions")
    op.execute("DROP FUNCTION public.cell_daily_conditions_scorer_guard()")
    op.drop_table("route_weekly_scores", schema="model")
    op.drop_table("condition_factors", schema="model")
    op.drop_index("ux_condition_models_one_active", "condition_models", schema="model")
    op.drop_table("condition_models", schema="model")
    op.drop_table("route_daily_scores", schema="model")
    op.drop_index("ux_daily_runs_one_published", "daily_runs", schema="model")
    op.drop_table("daily_runs", schema="model")
