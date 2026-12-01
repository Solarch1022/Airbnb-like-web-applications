from typing import NamedTuple

from fastapi import Depends, HTTPException

from app.dependencies.auth import require_authenticated_user
from app.models.auth import CurrentUser
from app.models.organisation import OrganisationContext, OrganisationRole
from app.models.property import Property
from app.services.organisation_service import (
    OrganisationPermissionError, OrganisationService, get_organisation_service,
)
from app.services.property_service import PropertyNotFoundError, PropertyService, get_property_service


class PropertyAccess(NamedTuple):
    property: Property
    context: OrganisationContext


def require_property_access(
    property_id: str,
    current_user: CurrentUser = Depends(require_authenticated_user),
    service: PropertyService = Depends(get_property_service),
    organisations: OrganisationService = Depends(get_organisation_service),
) -> PropertyAccess:
    try:
        property = service.get_by_id(property_id)
        context = organisations.get_context(current_user.account_id, property.organisation_id)
    except (PropertyNotFoundError, OrganisationPermissionError) as exc:
        raise HTTPException(status_code=404, detail="Property not found") from exc
    return PropertyAccess(property, context)


def require_property_read(access: PropertyAccess = Depends(require_property_access)) -> Property:
    return access.property


def require_property_admin(access: PropertyAccess = Depends(require_property_access)) -> Property:
    if access.context.membership.role != OrganisationRole.ADMIN:
        raise HTTPException(status_code=403, detail="Organisation admin role required")
    return access.property
