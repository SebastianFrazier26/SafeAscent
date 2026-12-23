"""Weather archive (migration 0021): one row per (bucket, series zone, year), one REAL array per daily variable."""

from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import REAL, CheckConstraint, DateTime, Integer, SmallInteger, Text, func
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base

_ARRAYS = ("tmax", "tmin", "precip_mm", "snowfall_cm", "wind_max_ms", "gust_max_ms")
_DAYS = "CASE WHEN (year % 4 = 0 AND year % 100 <> 0) OR year % 400 = 0 THEN 366 ELSE 365 END"


class WeatherArchive(Base):
    __tablename__ = "weather_archive"
    __table_args__ = (
        CheckConstraint("tz <> ''", name="weather_archive_tz_check"),
        CheckConstraint("year BETWEEN 1940 AND 2200", name="weather_archive_year_check"),
        CheckConstraint("origin IN ('bought', 'derived')", name="weather_archive_origin_check"),
        CheckConstraint(" AND ".join(f"array_ndims({a}) = 1 AND array_lower({a}, 1) = 1 AND cardinality({a}) = {_DAYS}"
                                     for a in _ARRAYS), name="weather_archive_days_check"),
        {"schema": "internal"},
    )

    grid_bucket: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    tz: Mapped[str] = mapped_column(Text, primary_key=True)
    year: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    tmax: Mapped[list[float | None]] = mapped_column(ARRAY(REAL))
    tmin: Mapped[list[float | None]] = mapped_column(ARRAY(REAL))
    precip_mm: Mapped[list[float | None]] = mapped_column(ARRAY(REAL))
    snowfall_cm: Mapped[list[float | None]] = mapped_column(ARRAY(REAL))
    wind_max_ms: Mapped[list[float | None]] = mapped_column(ARRAY(REAL))
    gust_max_ms: Mapped[list[float | None]] = mapped_column(ARRAY(REAL))
    ref_elevation_m: Mapped[float | None] = mapped_column(REAL)
    origin: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    archived_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
