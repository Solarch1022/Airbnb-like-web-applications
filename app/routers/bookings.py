import logging
from typing import Annotated

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response

from app.dao.booking_dao import GuestPermissionLost, OrganisationInactive
from app.dao.booking_index import BookingCursorError
from app.dependencies.auth import require_authenticated_user
from app.dependencies.booking import BookingAccess, require_booking_access, require_booking_approver
from app.dependencies.organisation import require_org_admin
from app.models.auth import CurrentUser
from app.models.booking import (
    BookingAction, BookingCancellation, BookingConfirmation, BookingCreate, BookingPage, BookingStatus,
)
from app.models.organisation import OrganisationContext
from app.models.property import BookingMode
from app.services.availability_service import PastCheckInError
from app.services.booking_service import (
    BookingBusyError, BookingConflictError, BookingService, IneligibleStayError, get_booking_service,
)
from app.services.property_service import PropertyNotFoundError


logger = logging.getLogger(__name__)


async def booking_response(response: Response):
    """Apply one error contract to booking reads, authorisation checks and writes."""
    response.headers["Cache-Control"] = "no-store"
    try:
        yield
    except GuestPermissionLost as exc:
        raise HTTPException(status_code=403, detail="This account cannot perform this booking action.") from exc
    except (PropertyNotFoundError, OrganisationInactive) as exc:
        raise HTTPException(status_code=404, detail="Listing not found") from exc
    except (PastCheckInError, IneligibleStayError, BookingCursorError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except BookingConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (BookingBusyError, ClientError, BotoCoreError) as exc:
        logger.warning("Booking operation unavailable (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=503, detail="Retry the same operation. For submissions, reuse the same Idempotency-Key.",
            headers={"Retry-After": "1"},
        ) from exc


router = APIRouter(tags=["bookings"], dependencies=[Depends(booking_response)], responses={
    401: {"description": "Sign in required"},
    403: {"description": "Booking action denied"},
    404: {"description": "Listing or booking not found"},
    409: {"description": "Booking state, dates, mode, price or idempotency conflict"},
    503: {"description": "Temporary failure. Retry the same operation."},
})
REPLAY = {200: {"model": BookingConfirmation, "description": "Original submission receipt"}}
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128,
                                      pattern=r"^[A-Za-z0-9._:-]+$")]
PageLimit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=1024)]


@router.post("/properties/{property_id}/bookings", status_code=201, responses=REPLAY)
def create_booking(
    property_id: str, payload: BookingCreate, response: Response, idempotency_key: IdempotencyKey,
    current_user: CurrentUser = Depends(require_authenticated_user),
    service: BookingService = Depends(get_booking_service),
) -> BookingConfirmation:
    """Confirm an INSTANT stay for the authenticated guest."""
    receipt, replayed = service.create(property_id, current_user.account_id, payload, idempotency_key)
    if replayed:
        response.status_code = 200
    return receipt


@router.post("/properties/{property_id}/booking-requests", status_code=201, responses=REPLAY)
def request_booking(
    property_id: str, payload: BookingCreate, response: Response, idempotency_key: IdempotencyKey,
    current_user: CurrentUser = Depends(require_authenticated_user),
    service: BookingService = Depends(get_booking_service),
) -> BookingConfirmation:
    """Submit a PENDING request. Dates remain open until an admin approves it."""
    receipt, replayed = service.create(
        property_id, current_user.account_id, payload, idempotency_key, mode=BookingMode.REQUEST,
    )
    if replayed:
        response.status_code = 200
    return receipt


@router.get("/me/bookings")
def my_bookings(
    status: BookingStatus | None = None, limit: PageLimit = 20, cursor: Cursor = None,
    current_user: CurrentUser = Depends(require_authenticated_user),
    service: BookingService = Depends(get_booking_service),
) -> BookingPage:
    """List my stays, newest first. Continue while next_cursor is present."""
    return service.list_bookings(guest_id=current_user.account_id, status=status, limit=limit, cursor=cursor)


@router.get("/organisations/{organisation_id}/bookings")
def host_bookings(
    status: BookingStatus | None = None, limit: PageLimit = 20, cursor: Cursor = None,
    context: OrganisationContext = Depends(require_org_admin),
    service: BookingService = Depends(get_booking_service),
) -> BookingPage:
    """Admin only. Use status=PENDING for the approval queue."""
    return service.list_bookings(
        organisation_id=context.organisation.organisation_id, status=status, limit=limit, cursor=cursor,
    )


@router.get("/bookings/{booking_id}")
def get_booking(access: BookingAccess = Depends(require_booking_access)) -> BookingConfirmation:
    """Read current status even if the original submission receipt is older."""
    return access.booking.receipt()


@router.post("/bookings/{booking_id}/approve")
def approve_booking(
    action: BookingAction | None = None,
    access: BookingAccess = Depends(require_booking_approver),
    service: BookingService = Depends(get_booking_service),
) -> BookingConfirmation:
    """Approve a pending REQUEST and reserve all nights atomically."""
    return service.transition(access.booking, "CONFIRMED", access.actor_id)


@router.post("/bookings/{booking_id}/reject")
def reject_booking(
    action: BookingAction | None = None,
    access: BookingAccess = Depends(require_booking_approver),
    service: BookingService = Depends(get_booking_service),
) -> BookingConfirmation:
    """Reject a pending REQUEST without changing the calendar."""
    return service.transition(access.booking, "REJECTED", access.actor_id)


@router.post("/bookings/{booking_id}/cancel")
def cancel_booking(
    action: BookingCancellation | None = None,
    access: BookingAccess = Depends(require_booking_access),
    service: BookingService = Depends(get_booking_service),
) -> BookingConfirmation:
    """Withdraw a pending request anytime. Cancel confirmed stays only before local check-in day."""
    return service.transition(
        access.booking, "CANCELLED", access.actor_id,
        expected_status=action.expected_status if action else None,
    )
