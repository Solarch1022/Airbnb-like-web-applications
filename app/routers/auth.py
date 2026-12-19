from app.dependencies.auth import require_authenticated_user
from app.models.auth import CurrentUser

import jwt

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    status,
)

from app.models.auth import (
    SignupRequest,
    SignupResponse,
    VerifyOTPRequest,
    VerifyOTPResponse,
    CompleteSignupRequest,
    CompleteSignupResponse,
    RefreshRequest,
    RefreshResponse,
    LoginRequest,
    LoginResponse,
)
from app.services.complete_signup_service import (
    CompleteSignupService,
    InvalidRegistration,
    get_complete_signup_service,
)
from app.services.signup_service import SignupService, get_signup_service
from app.services.refresh_service import (
    RefreshService,
    get_refresh_service,
)
from app.services.login_service import (
    LoginService,
    LoginStatus,
    get_login_service,
)


router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/signup",
    response_model=SignupResponse,
    status_code=status.HTTP_200_OK,
)
def signup(
    payload: SignupRequest,
    service: SignupService = Depends(get_signup_service),
) -> SignupResponse:
    service.start_signup(str(payload.email))

    return SignupResponse(
        message="Verification code sent"
    )

@router.post(
    "/verify",
    response_model=VerifyOTPResponse,
    status_code=status.HTTP_200_OK,
)
def verify_signup(
    payload: VerifyOTPRequest,
    service: SignupService = Depends(get_signup_service),
) -> VerifyOTPResponse:
    result = service.verify_signup_otp(
        email=str(payload.email),
        code=payload.code,
    )

    if not result:
        return VerifyOTPResponse(
            message="Verification failed"
        )

    if isinstance(result, str):
        return VerifyOTPResponse(
            message="Account verified",
            registration_token=result,
        )

    return VerifyOTPResponse(
        message="Account verified"
    )

@router.post(
    "/complete-signup",
    response_model=CompleteSignupResponse,
    responses={401: {"description": "Invalid or expired registration token"}},
    status_code=status.HTTP_200_OK,
)
def complete_signup(
    payload: CompleteSignupRequest,
    service: CompleteSignupService = Depends(
        get_complete_signup_service
    ),
) -> CompleteSignupResponse:
    try:
        refresh_token = service.complete_signup(
            registration_token=payload.registration_token,
            password=payload.password,
            first_name=payload.first_name,
            last_name=payload.last_name,
        )
    except (jwt.InvalidTokenError, InvalidRegistration) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired registration token",
        ) from exc

    return CompleteSignupResponse(
        message="Signup completed",
        refresh_token=refresh_token,
    )

@router.post(
    "/login",
    response_model=LoginResponse,
    status_code=status.HTTP_200_OK,
)
def login(
    payload: LoginRequest,
    service: LoginService = Depends(
        get_login_service
    ),
) -> LoginResponse:
    result = service.login(
        email=str(payload.email),
        password=payload.password,
    )

    if result.status == LoginStatus.INVALID_CREDENTIALS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid credentials",
        )

    return LoginResponse(
        refresh_token=result.refresh_token,
    )


@router.post(
    "/refresh",
    response_model=RefreshResponse,
    responses={401: {"description": "Invalid or expired refresh credentials"}},
)
def refresh(
    request: RefreshRequest,
    service: RefreshService = Depends(
        get_refresh_service
    ),
) -> RefreshResponse:
    try:
        access_token = service.refresh(
            refresh_token=request.refresh_token,
        )
    except (ValueError, jwt.InvalidTokenError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired refresh credentials",
        ) from exc

    return RefreshResponse(
        access_token=access_token,
    )

@router.get(
    "/me",
    response_model=CurrentUser,
)
def get_me(
    current_user: CurrentUser = Depends(require_authenticated_user),
) -> CurrentUser:
    return current_user
