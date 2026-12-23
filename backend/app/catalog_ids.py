"""Catalog id ranges, shared by the models and the jobs without importing either.

MP ids are below 1e9 (2026: about 2.1e8). Reviewed supplemental routes and areas (migration 0010s)
take ids at or above SUPPLEMENTAL_ID_FLOOR, so the two never collide and the id alone says which
source a catalog row came from."""

SUPPLEMENTAL_ID_FLOOR = 8_000_000_000
