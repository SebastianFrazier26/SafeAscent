"""Daily scores (spec 2026-12-22): the nightly run registry and its per-route day rows in schema model,
and the forecast-only weather fields in a small rolling public table. RR, type group and confidence are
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
CM_SOURCES = "('rules', 'disabled', 'no_forecast')"
# NaN sorts above every number in Postgres, so "< 'Infinity'" refuses NaN as well as +inf.
FINITE = " AND ".join(f"({c} > '-Infinity'::float4 AND {c} < 'Infinity'::float4)"
                      for c in ("cm", "cm_lo", "cm_hi", "percentile", "pct_q05", "pct_q95"))


def upgrade() -> None:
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
        sa.CheckConstraint(f"status IN {RUN_STATUSES}", name="daily_runs_status_check"),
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
        "forecast_cell_extras",
        sa.Column("grid_bucket", sa.Integer(), nullable=False),
        sa.Column("tz", sa.Text(), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("rain_mm", sa.REAL(), nullable=True),
        sa.Column("weather_code", sa.SmallInteger(), nullable=True),
        sa.Column("precip_prob_max", sa.SmallInteger(), nullable=True),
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
    # Every row here is re-derivable by the next nightly run, so a downgrade never loses paid data.
    op.drop_table("forecast_cell_extras")
    op.drop_table("route_daily_scores", schema="model")
    op.drop_index("ux_daily_runs_one_published", "daily_runs", schema="model")
    op.drop_table("daily_runs", schema="model")
