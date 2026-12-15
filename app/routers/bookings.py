import logging

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, Header, HTTPException, Response

from app.dao.booking_dao import GuestPermissionLost, OrganisationInactive
from app.dependencies.auth import require_authenticated_user
from app.models.auth import CurrentUser
from app.models.booking import BookingConfirmation, BookingCreate
from app.services.availability_service import PastCheckInError
from app.services.booking_service import (
    BookingBusyError, BookingConflictError, BookingService, IneligibleStayError, get_booking_service,
)
from app.services.property_service import PropertyNotFoundError


router = APIRouter(tags=["bookings"])
logger = logging.getLogger(__name__)


@router.post(
    "/properties/{property_id}/bookings", response_model=BookingConfirmation, status_code=201,
    responses={
        200: {"model": BookingConfirmation, "description": "Prior confirmation for this request"},
        401: {"description": "Sign in required"},
        403: {"description": "Guest cannot book this listing"},
        404: {"description": "Listing not found"},
        409: {"description": "Unavailable dates, mode, price or idempotency conflict"},
        503: {"description": "Retry the same request with the same key"},
    },
)
def create_booking(
    property_id: str, payload: BookingCreate, response: Response,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$"),
    current_user: CurrentUser = Depends(require_authenticated_user),
    service: BookingService = Depends(get_booking_service),
) -> BookingConfirmation:
    """Confirm an INSTANT stay for the authenticated guest."""
    try:
        receipt, replayed = service.create(property_id, current_user.account_id, payload, idempotency_key)
    except GuestPermissionLost as exc:
        raise HTTPException(status_code=403, detail="You cannot book this listing with this account.") from exc
    except (PropertyNotFoundError, OrganisationInactive) as exc:
        raise HTTPException(status_code=404, detail="Listing not found") from exc
    except (PastCheckInError, IneligibleStayError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except BookingConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (BookingBusyError, ClientError, BotoCoreError) as exc:
        logger.warning("Booking could not be confirmed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=503, detail="Retry the same booking with the same Idempotency-Key.",
            headers={"Retry-After": "1"},
        ) from exc

    response.headers["Cache-Control"] = "no-store"
    if replayed:
        response.status_code = 200
    return receipt
