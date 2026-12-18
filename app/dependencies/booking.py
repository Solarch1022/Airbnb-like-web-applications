"""Resource-scoped access to current bookings."""

from typing import NamedTuple

from fastapi import Depends, HTTPException

from app.dao.booking_dao import BookingDAO, get_booking_dao
from app.dependencies.auth import require_authenticated_user
from app.models.auth import CurrentUser
from app.models.booking import Booking
from app.models.organisation import OrganisationRole
from app.services.organisation_service import (
    OrganisationPermissionError, OrganisationService, get_organisation_service,
)


class BookingAccess(NamedTuple):
    booking: Booking
    actor_id: str


def require_booking_access(
    booking_id: str,
    current_user: CurrentUser = Depends(require_authenticated_user),
    bookings: BookingDAO = Depends(get_booking_dao),
    organisations: OrganisationService = Depends(get_organisation_service),
) -> BookingAccess:
    """Only the guest and the booking's host admin can see or cancel it."""
    missing = HTTPException(status_code=404, detail="Booking not found")
    booking = bookings.get_booking(booking_id)
    if booking is None:
        raise missing
    actor = current_user.account_id
    if actor != booking.guest_id:
        try:
            context = organisations.get_context(actor, booking.organisation_id)
        except OrganisationPermissionError as exc:
            raise missing from exc
        if context.membership.role != OrganisationRole.ADMIN:
            raise missing
    return BookingAccess(booking, actor)


def require_booking_approver(access: BookingAccess = Depends(require_booking_access)) -> BookingAccess:
    # A requester promoted to admin cannot decide their own request.
    if access.actor_id == access.booking.guest_id:
        raise HTTPException(status_code=403, detail="The requester cannot approve or reject this booking.")
    return access
