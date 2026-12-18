from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import HTMLResponse

from app.dao.organisation_dao import OrganisationDAO, get_organisation_dao
from app.models.availability import AvailabilityQuery, AvailabilityResult
from app.models.property import PublicProperty, PublicPropertyPage
from app.services.availability_service import AvailabilityService, PastCheckInError, get_availability_service
from app.services.property_service import PropertyCursorError, PropertyNotFoundError, PropertyService, get_property_service


router = APIRouter(tags=["public listings"])


@router.get("/public/properties", response_model=PublicPropertyPage)
def list_public_properties(
    city: str = Query(min_length=1, max_length=200),
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None, min_length=1, max_length=2048),
    organisations: OrganisationDAO = Depends(get_organisation_dao),
    service: PropertyService = Depends(get_property_service),
) -> PublicPropertyPage:
    try:
        return service.list_public(city, limit, cursor, organisations)
    except PropertyCursorError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/public/properties/{property_id}", response_model=PublicProperty)
def get_public_property(
    property_id: str,
    organisations: OrganisationDAO = Depends(get_organisation_dao),
    service: PropertyService = Depends(get_property_service),
) -> PublicProperty:
    try:
        return service.public_property(service.get_by_id(property_id), organisations)
    except PropertyNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Listing not found") from exc


@router.get("/public/properties/{property_id}/availability", response_model=AvailabilityResult)
def check_availability(
    property_id: str,
    stay: Annotated[AvailabilityQuery, Query()],
    response: Response,
    service: AvailabilityService = Depends(get_availability_service),
) -> AvailabilityResult:
    """Check a stay without reserving dates. The end date is the day of departure."""
    response.headers["Cache-Control"] = "no-store"
    try:
        return service.check(property_id, stay)
    except PropertyNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Listing not found") from exc
    except PastCheckInError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/listings", response_class=HTMLResponse, include_in_schema=False)
def listings_page() -> HTMLResponse:
    page = Path(__file__).resolve().parents[1] / "templates" / "listings.html"
    return HTMLResponse(page.read_text(encoding="utf-8"))
