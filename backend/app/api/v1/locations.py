"""
Locations API endpoints.
Uses mp_locations table for Mountain Project climbing areas.
"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func

from app.db.session import get_db
from app.models.mp_location import MpLocation
from app.models.mp_route import MpRoute
from app.api.v1.search import SEARCH_MAX_LENGTH, SEARCH_MAX_LIMIT, SEARCH_MIN_LENGTH, contains_pattern, search_term
from app.schemas.mp_location import MpLocationResponse, MpLocationListResponse

router = APIRouter()


@router.get("/locations", response_model=MpLocationListResponse)
async def list_locations(
    search: str = Query(..., min_length=SEARCH_MIN_LENGTH, max_length=SEARCH_MAX_LENGTH,
                        description="Search location name (case-insensitive)"),
    limit: int = Query(5, ge=1, le=SEARCH_MAX_LIMIT, description="Number of results to return"),
    db: AsyncSession = Depends(get_db),
):
    """
    Typeahead search over climbing locations/areas, most routes first. Not a listing: a search
    term is required and there is no paging (owner ruling 2026-12-22).
    """
    query = (
        select(MpLocation, func.count(MpRoute.mp_route_id).label('route_count'))
        .outerjoin(MpRoute, MpLocation.mp_id == MpRoute.location_id)
        .where(MpLocation.name.ilike(contains_pattern(search_term(search)), escape="\\"))
        .group_by(MpLocation.mp_id)
        .order_by(func.count(MpRoute.mp_route_id).desc())
        .limit(limit)
    )
    rows = (await db.execute(query)).all()

    locations_with_counts = []
    for location, route_count in rows:
        location_dict = MpLocationResponse.model_validate(location).model_dump()
        location_dict['route_count'] = route_count
        locations_with_counts.append(location_dict)

    return MpLocationListResponse(
        total=len(locations_with_counts),
        data=locations_with_counts
    )
