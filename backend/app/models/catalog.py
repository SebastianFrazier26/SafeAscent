"""Route catalog (migration 0008): derived columns keyed by the MP ids, plus reviewed supplemental routes
under ids at or above SUPPLEMENTAL_ID_FLOOR (migration 0010s), whose names and facts live in their own tables."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.catalog_ids import SUPPLEMENTAL_ID_FLOOR
from app.models.types import Ltree


def _mp_part(col: str) -> Computed:
    return Computed(f"CASE WHEN {col} < {SUPPLEMENTAL_ID_FLOOR} THEN {col} END", persisted=True)


def _supp_part(col: str) -> Computed:
    return Computed(f"CASE WHEN {col} >= {SUPPLEMENTAL_ID_FLOOR} THEN {col} END", persisted=True)


def _source(col: str) -> Computed:
    return Computed(f"CASE WHEN {col} >= {SUPPLEMENTAL_ID_FLOOR} THEN 'supplemental' ELSE 'mp' END", persisted=True)


class CanonicalArea(Base):
    __tablename__ = "canonical_areas"
    __table_args__ = (
        CheckConstraint("tree_status IN ('us', 'foreign_root', 'cycle', 'orphan_parent')",
                        name="canonical_areas_tree_status_check"),
        CheckConstraint("(path IS NOT NULL) = (tree_status IN ('us', 'foreign_root'))", name="canonical_areas_path_check"),
        CheckConstraint("(state_code IS NOT NULL) = (tree_status = 'us')", name="canonical_areas_state_check"),
        CheckConstraint("state_code IS NULL OR state_code ~ '^[A-Z]{2}$'", name="canonical_areas_state_format_check"),
        CheckConstraint("coord_precision IN ('own', 'inherited', 'none')", name="canonical_areas_coord_precision_check"),
        CheckConstraint("(lat IS NULL) = (lon IS NULL)", name="canonical_areas_pair_check"),
        CheckConstraint("(coord_precision = 'none') = (lat IS NULL)", name="canonical_areas_coords_check"),
        CheckConstraint("(coord_precision = 'none') = (coord_source_id IS NULL)", name="canonical_areas_source_check"),
        CheckConstraint("(point_key IS NULL) = (lat IS NULL)", name="canonical_areas_point_key_check"),
        Index("ix_canonical_areas_path", "path", postgresql_using="gist"),
        Index("ix_canonical_areas_point_key", "point_key"),
    )

    area_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    # The id range is the provenance (0010s): each half keeps the foreign key the single FK did.
    mp_location_id: Mapped[int | None] = mapped_column(
        BigInteger, _mp_part("area_id"), ForeignKey("mp_locations.mp_id", ondelete="RESTRICT"))
    supplemental_area_id: Mapped[int | None] = mapped_column(
        BigInteger, _supp_part("area_id"), ForeignKey("supplemental_areas.area_id", ondelete="RESTRICT"))
    catalog_source: Mapped[str | None] = mapped_column(Text, _source("area_id"))
    parent_id: Mapped[int | None] = mapped_column(BigInteger)
    path: Mapped[str | None] = mapped_column(Ltree())
    depth: Mapped[int | None] = mapped_column(SmallInteger)
    tree_status: Mapped[str] = mapped_column(Text)
    state_code: Mapped[str | None] = mapped_column(Text)
    lat: Mapped[float | None] = mapped_column(Float)
    lon: Mapped[float | None] = mapped_column(Float)
    coord_precision: Mapped[str] = mapped_column(Text)
    coord_source_id: Mapped[int | None] = mapped_column(BigInteger)
    point_key: Mapped[str | None] = mapped_column(Text)
    catalog_version: Mapped[str] = mapped_column(Text)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))


class CanonicalRoute(Base):
    __tablename__ = "canonical_routes"
    __table_args__ = (
        CheckConstraint(
            "type_group IS NULL OR type_group IN ('sport', 'trad', 'alpine', 'ice', 'mixed', 'rock', 'unknown')",
            name="canonical_routes_type_group_check"),
        CheckConstraint("unscorable_reason IS NULL OR unscorable_reason IN "
                        "('boulder', 'no_area', 'not_us', 'unknown_type', 'no_coordinates', 'withdrawn')",
                        name="canonical_routes_reason_check"),
        CheckConstraint("scorable = (unscorable_reason IS NULL)", name="canonical_routes_scorable_check"),
        CheckConstraint("(is_boulder AND type_group IS NULL AND NOT scorable) OR (NOT is_boulder AND type_group IS NOT NULL)",
                        name="canonical_routes_boulder_check"),
        Index("ix_canonical_routes_area", "area_id"),
    )

    route_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    mp_route_id: Mapped[int | None] = mapped_column(
        BigInteger, _mp_part("route_id"), ForeignKey("mp_routes.mp_route_id", ondelete="RESTRICT"))
    supplemental_route_id: Mapped[int | None] = mapped_column(
        BigInteger, _supp_part("route_id"), ForeignKey("supplemental_routes.route_id", ondelete="RESTRICT"))
    catalog_source: Mapped[str | None] = mapped_column(Text, _source("route_id"))
    area_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("canonical_areas.area_id", ondelete="RESTRICT"))
    type_group: Mapped[str | None] = mapped_column(Text)
    is_boulder: Mapped[bool] = mapped_column(Boolean)
    disciplines: Mapped[list[str]] = mapped_column(ARRAY(Text))
    type_rule_version: Mapped[str] = mapped_column(Text)
    scorable: Mapped[bool] = mapped_column(Boolean)
    unscorable_reason: Mapped[str | None] = mapped_column(Text)
    facts_sha256: Mapped[str] = mapped_column(Text)
    catalog_version: Mapped[str] = mapped_column(Text)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))


class SupplementalArea(Base):
    """A researched place for a supplemental route (0010s): its own point from a public source."""

    __tablename__ = "supplemental_areas"
    __table_args__ = (
        CheckConstraint(f"area_id >= {SUPPLEMENTAL_ID_FLOOR}", name="supplemental_areas_id_range_check"),
        CheckConstraint("state_code ~ '^[A-Z]{2}$'", name="supplemental_areas_state_check"),
    )

    area_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(Text)
    state_code: Mapped[str] = mapped_column(Text)
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    coord_of: Mapped[str] = mapped_column(Text)
    source_url: Mapped[str] = mapped_column(Text)
    review_version: Mapped[str] = mapped_column(Text)
    facts_sha256: Mapped[str] = mapped_column(Text)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SupplementalRoute(Base):
    """A reviewed route the MP copy lacks at a usable place (0010s); never MP data."""

    __tablename__ = "supplemental_routes"
    __table_args__ = (
        CheckConstraint(f"route_id >= {SUPPLEMENTAL_ID_FLOOR}", name="supplemental_routes_id_range_check"),
        CheckConstraint("type_group IN ('sport', 'trad', 'alpine', 'ice', 'mixed', 'rock')",
                        name="supplemental_routes_type_group_check"),
        CheckConstraint("status IN ('active', 'withdrawn')", name="supplemental_routes_status_check"),
        Index("ix_supplemental_routes_area", "area_id"),
    )

    route_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    supp_id: Mapped[str] = mapped_column(Text, unique=True)
    name: Mapped[str] = mapped_column(Text)
    aliases: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    area_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("supplemental_areas.area_id", ondelete="RESTRICT"))
    type_group: Mapped[str] = mapped_column(Text)
    grade: Mapped[str | None] = mapped_column(Text)
    source_url: Mapped[str] = mapped_column(Text)
    researched_on: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(Text)
    review_version: Mapped[str] = mapped_column(Text)
    facts_sha256: Mapped[str] = mapped_column(Text)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RouteTickScrape(Base):
    """The tick-source seam: one row per route a tick loader has read (DP9)."""

    __tablename__ = "route_tick_scrapes"
    __table_args__ = (
        CheckConstraint("source IN ('mp_scrape')", name="route_tick_scrapes_source_check"),
        CheckConstraint("complete = (complete_through IS NOT NULL)", name="route_tick_scrapes_complete_check"),
        CheckConstraint("complete OR total_ticks IS NULL", name="route_tick_scrapes_total_check"),
        CheckConstraint("total_ticks IS NULL OR total_ticks >= 0", name="route_tick_scrapes_count_check"),
        {"schema": "internal"},
    )

    mp_route_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("mp_routes.mp_route_id", ondelete="RESTRICT"),
                                             primary_key=True, autoincrement=False)
    source: Mapped[str] = mapped_column(Text)
    scraped_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    complete: Mapped[bool] = mapped_column(Boolean)
    complete_through: Mapped[date | None] = mapped_column(Date)
    total_ticks: Mapped[int | None] = mapped_column(Integer)
    loaded_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
