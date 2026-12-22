"""map_hidden_routes: routes the map leaves out, as data (owner 2026-12-21: "move into the data").

Replaces the two route names hard-coded in the map queries. A table keyed by route id rather than a
column on mp_routes: a catalog reload rewrites mp_routes rows and would drop a column flag, and a
row here records why the route is hidden and when. No foreign key, for the same reason (a reload
must not cascade into, or be blocked by, these rows). The rows are written in the owner session
(docs/runbooks/2026-12-21-0016-map-hidden-routes.md), never by the API or a job.
"""

import sqlalchemy as sa
from alembic import op

revision = "0016_map_hidden_routes"
down_revision = "0015_search_trgm_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "map_hidden_routes",
        sa.Column("mp_route_id", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("hidden_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("reason <> ''", name="map_hidden_routes_reason_check"),
    )


def downgrade() -> None:
    rows = op.get_bind().exec_driver_sql("SELECT count(*) FROM map_hidden_routes").scalar_one()
    if rows:
        raise RuntimeError(f"refusing to downgrade 0016: map_hidden_routes has {rows} rows (owner decisions)")
    op.drop_table("map_hidden_routes")
