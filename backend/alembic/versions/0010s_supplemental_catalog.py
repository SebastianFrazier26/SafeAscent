"""Supplemental routes merged into the catalog (owner ruling 2026-12-21, links page v2: "Merge into
the main list"). Routes the MP copy lacks at a usable place are researched from public sources,
reviewed, and loaded by app.pipelines.supplemental_catalog into canonical_areas/canonical_routes
under ids at or above SUPPLEMENTAL_ID_FLOOR, which no MP id reaches. Their names and facts live in
supplemental_areas/supplemental_routes, never in the MP tables.

The id range is the provenance: generated columns split each catalog id into an MP id or a
supplemental id, and each carries the foreign key the old single FK did, so an MP row is still
pinned to mp_routes/mp_locations and a supplemental row to its own table. A withdrawn supplemental
route stays (links may name it) but is unscorable ('withdrawn')."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0010s_supplemental_catalog"
down_revision = "0010_accident_route_links"
branch_labels = None
depends_on = None

FLOOR = 8_000_000_000
TYPE_GROUPS = "('sport', 'trad', 'alpine', 'ice', 'mixed', 'rock')"
OLD_REASONS = "('boulder', 'no_area', 'not_us', 'unknown_type', 'no_coordinates')"
NEW_REASONS = "('boulder', 'no_area', 'not_us', 'unknown_type', 'no_coordinates', 'withdrawn')"


def _stamps() -> list[sa.Column]:
    return [
        sa.Column("review_version", sa.Text(), nullable=False),
        sa.Column("facts_sha256", sa.Text(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    ]


def _split(table: str, id_col: str, mp_col: str, mp_ref: str, supp_col: str, supp_ref: str) -> None:
    op.drop_constraint(f"{table}_{id_col}_fkey", table, type_="foreignkey")
    op.execute(f"ALTER TABLE {table} ADD COLUMN {mp_col} bigint "
               f"GENERATED ALWAYS AS (CASE WHEN {id_col} < {FLOOR} THEN {id_col} END) STORED")
    op.execute(f"ALTER TABLE {table} ADD COLUMN {supp_col} bigint "
               f"GENERATED ALWAYS AS (CASE WHEN {id_col} >= {FLOOR} THEN {id_col} END) STORED")
    op.execute(f"ALTER TABLE {table} ADD COLUMN catalog_source text "
               f"GENERATED ALWAYS AS (CASE WHEN {id_col} >= {FLOOR} THEN 'supplemental' ELSE 'mp' END) STORED")
    op.create_foreign_key(f"{table}_{mp_col}_fkey", table, mp_ref.split(".")[0], [mp_col], [mp_ref.split(".")[1]],
                          ondelete="RESTRICT")
    op.create_foreign_key(f"{table}_{supp_col}_fkey", table, supp_ref.split(".")[0], [supp_col],
                          [supp_ref.split(".")[1]], ondelete="RESTRICT")


def _unsplit(table: str, id_col: str, mp_col: str, mp_ref: str, supp_col: str) -> None:
    op.drop_constraint(f"{table}_{supp_col}_fkey", table, type_="foreignkey")
    op.drop_constraint(f"{table}_{mp_col}_fkey", table, type_="foreignkey")
    for col in ("catalog_source", supp_col, mp_col):
        op.drop_column(table, col)
    op.create_foreign_key(f"{table}_{id_col}_fkey", table, mp_ref.split(".")[0], [id_col], [mp_ref.split(".")[1]],
                          ondelete="RESTRICT")


def upgrade() -> None:
    op.create_table(
        "supplemental_areas",
        sa.Column("area_id", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("state_code", sa.Text(), nullable=False),
        sa.Column("lat", sa.Float(), nullable=False),
        sa.Column("lon", sa.Float(), nullable=False),
        sa.Column("coord_of", sa.Text(), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        *_stamps(),
        sa.CheckConstraint(f"area_id >= {FLOOR}", name="supplemental_areas_id_range_check"),
        sa.CheckConstraint("state_code ~ '^[A-Z]{2}$'", name="supplemental_areas_state_check"),
    )
    op.create_table(
        "supplemental_routes",
        sa.Column("route_id", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("supp_id", sa.Text(), nullable=False, unique=True),
        sa.Column("name", sa.Text(), nullable=False),
        # Other names the records use for the route ("Hogsback" for the South Side of Mount Hood).
        sa.Column("aliases", postgresql.ARRAY(sa.Text()), server_default="{}", nullable=False),
        sa.Column("area_id", sa.BigInteger(), sa.ForeignKey("supplemental_areas.area_id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("type_group", sa.Text(), nullable=False),
        sa.Column("grade", sa.Text(), nullable=True),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("researched_on", sa.Date(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        *_stamps(),
        sa.CheckConstraint(f"route_id >= {FLOOR}", name="supplemental_routes_id_range_check"),
        sa.CheckConstraint(f"type_group IN {TYPE_GROUPS}", name="supplemental_routes_type_group_check"),
        sa.CheckConstraint("status IN ('active', 'withdrawn')", name="supplemental_routes_status_check"),
    )
    op.create_index("ix_supplemental_routes_area", "supplemental_routes", ["area_id"])
    _split("canonical_areas", "area_id", "mp_location_id", "mp_locations.mp_id",
           "supplemental_area_id", "supplemental_areas.area_id")
    _split("canonical_routes", "route_id", "mp_route_id", "mp_routes.mp_route_id",
           "supplemental_route_id", "supplemental_routes.route_id")
    op.drop_constraint("canonical_routes_reason_check", "canonical_routes", type_="check")
    op.create_check_constraint("canonical_routes_reason_check", "canonical_routes",
                               f"unscorable_reason IS NULL OR unscorable_reason IN {NEW_REASONS}")


def downgrade() -> None:
    bind = op.get_bind()
    for table, col in (("canonical_routes", "route_id"), ("canonical_areas", "area_id")):
        n = bind.exec_driver_sql(f"SELECT count(*) FROM {table} WHERE {col} >= {FLOOR}").scalar_one()
        if n:
            raise RuntimeError(f"refusing to downgrade 0010s: {table} holds {n} supplemental rows")
    for table in ("supplemental_routes", "supplemental_areas"):
        n = bind.exec_driver_sql(f"SELECT count(*) FROM {table}").scalar_one()
        if n:
            raise RuntimeError(f"refusing to downgrade 0010s: {table} has {n} rows")
    op.drop_constraint("canonical_routes_reason_check", "canonical_routes", type_="check")
    op.create_check_constraint("canonical_routes_reason_check", "canonical_routes",
                               f"unscorable_reason IS NULL OR unscorable_reason IN {OLD_REASONS}")
    _unsplit("canonical_routes", "route_id", "mp_route_id", "mp_routes.mp_route_id", "supplemental_route_id")
    _unsplit("canonical_areas", "area_id", "mp_location_id", "mp_locations.mp_id", "supplemental_area_id")
    op.drop_index("ix_supplemental_routes_area", table_name="supplemental_routes")
    op.drop_table("supplemental_routes")
    op.drop_table("supplemental_areas")
