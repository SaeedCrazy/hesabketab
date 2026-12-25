"""مسیرهای `/auth` (۰۲ §۶). ورود، عامل دوم، رمز و نشست؛ سرویس تراکنش‌هایش را خودش باز می‌کند.

`tx=READ` در این مسیرها یعنی «hk_route تراکنشی باز نمی‌کند»: ورود در کسب‌وکار فقط‌خواندنی هم کار می‌کند، چون جدول‌های
هویت مستأجر ندارند. این مسیرها `Idempotency-Key` ندارند؛ پاسخشان راز دارد و تکرارشان نشست یا کد تازه است.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status

from hesabketab.core.api.identity_auth import AuthService
from hesabketab.core.api.identity_auth_dto import (
    AuthCall,
    DeviceChallenge,
    DeviceChallengeRequest,
    DeviceChallengeResponse,
    DeviceTokenIssued,
    HandoffClaim,
    LoginResult,
    MfaVerify,
    OtpChallengeRef,
    OtpRequest,
    OtpVerify,
    PasswordChange,
    PasswordLogin,
    PasswordReset,
    PinLogin,
    RecoveryCodes,
    SessionIssued,
    TenantSwitch,
    TenantSwitched,
    TotpConfirm,
    TotpConfirmed,
    TotpEnroll,
    TotpEnrollment,
)
from hesabketab.core.http.identity_cookies import clear_session, deliver
from hesabketab.core.infra.identity_runtime import identity_lifespan
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.http.headers import presented_secret
from hesabketab.kernel.http.route import hk_route
from hesabketab.kernel.http.state import host_tenant, request_context

__all__ = ["Call", "auth_call", "router"]

router = APIRouter(tags=["core"], lifespan=identity_lifespan)
_auth = AuthService()


async def auth_call(request: Request) -> AuthCall:
    host = host_tenant(request)
    if host is None:
        raise ProblemError(ErrorCode.TENANT_NOT_FOUND)
    presented = presented_secret(request.scope)
    token = presented[1] if presented is not None and presented[0] != "api_key" else None
    return AuthCall(ctx=request_context(request), host=host, token=token)


Call = Annotated[AuthCall, Depends(auth_call)]


def _delivered(result: LoginResult, response: Response) -> LoginResult:
    if result.session is None:
        return result
    return result.model_copy(update={"session": deliver(result.session, response)})


@router.post("/auth/login", operation_id="core_auth_login")
@hk_route(permission=None, tx=TxMode.READ, public=True)
async def login(body: PasswordLogin, call: Call, response: Response) -> LoginResult:
    """Sign in with a password. An unknown name, a wrong password, a locked account and a person who is not a member of
    this workspace all get the same answer."""
    return _delivered(await _auth.login_password(body, call), response)


@router.post("/auth/otp/request", operation_id="core_auth_otp_request", status_code=status.HTTP_202_ACCEPTED)
@hk_route(permission=None, tx=TxMode.READ, public=True)
async def request_otp(body: OtpRequest, call: Call) -> OtpChallengeRef:
    """Send a one-time code by SMS. The answer is the same whether the number is known or not."""
    return await _auth.request_otp(body, call)


@router.post("/auth/otp/verify", operation_id="core_auth_otp_verify")
@hk_route(permission=None, tx=TxMode.READ, public=True)
async def verify_otp(body: OtpVerify, call: Call, response: Response) -> LoginResult:
    """Sign in with the code, or prove the number of an invitation. A code for a password reset goes to
    `/auth/password/reset` and a second factor to `/auth/mfa/verify`."""
    return _delivered(await _auth.verify_otp(body, call), response)


@router.post("/auth/mfa/verify", operation_id="core_auth_mfa_verify")
@hk_route(permission=None, tx=TxMode.READ, public=True)
async def verify_mfa(body: MfaVerify, call: Call, response: Response) -> LoginResult:
    """Second step of a login (with `mfa_token`), or a fresh second factor for the open session (without it), which
    critical actions ask for after 15 minutes."""
    return _delivered(await _auth.verify_mfa(body, call), response)


@router.post("/auth/device/challenge", operation_id="core_auth_device_challenge")
@hk_route(permission=None, tx=TxMode.READ, public=True)
async def device_challenge(body: DeviceChallengeRequest, call: Call) -> DeviceChallenge:
    """A challenge for an enrolled device to sign. An unknown device gets one as well."""
    return await _auth.device_challenge(body, call)


@router.post("/auth/device/token", operation_id="core_auth_device_token")
@hk_route(permission=None, tx=TxMode.READ, public=True)
async def device_token(body: DeviceChallengeResponse, call: Call) -> DeviceTokenIssued:
    """Exchange a signed challenge for a device token that lives one hour. A challenge works once."""
    return await _auth.device_token(body, call)


@router.post("/auth/pin-login", operation_id="core_auth_pin_login")
@hk_route(permission=None, tx=TxMode.READ)
async def pin_login(body: PinLogin, call: Call) -> SessionIssued:
    """Sign in with a PIN on an active device. Send the device token as the bearer credential."""
    return await _auth.pin_login(body, call)


@router.post("/auth/logout", operation_id="core_auth_logout", status_code=status.HTTP_204_NO_CONTENT)
@hk_route(permission=None, tx=TxMode.READ, personal=True)
async def logout(call: Call, response: Response) -> None:
    """End this session."""
    await _auth.logout(call)
    clear_session(response)


@router.post("/auth/logout-all", operation_id="core_auth_logout_all", status_code=status.HTTP_204_NO_CONTENT)
@hk_route(permission=None, tx=TxMode.READ, personal=True)
async def logout_all(call: Call, response: Response) -> None:
    """End every session of this person on every workspace and device."""
    await _auth.logout_all(call)
    clear_session(response)


@router.post("/auth/switch-tenant", operation_id="core_auth_switch_tenant")
@hk_route(permission=None, tx=TxMode.READ, personal=True)
async def switch_tenant(body: TenantSwitch, call: Call, response: Response) -> TenantSwitched:
    """Go to another workspace of yours. A workspace on another host name answers `handoff`: open that host and post
    the token to `/auth/session-handoff` within 60 seconds. The current workspace answers `ok` with a rotated token."""
    result = await _auth.switch_tenant(body, call)
    if result.session is None:
        return result
    return result.model_copy(update={"session": deliver(result.session, response)})


@router.post("/auth/session-handoff", operation_id="core_auth_session_handoff")
@hk_route(permission=None, tx=TxMode.READ, public=True)
async def session_handoff(body: HandoffClaim, call: Call, response: Response) -> SessionIssued:
    """Exchange the one-time token of `/auth/switch-tenant` for a session on this host. A browser that is signed in as
    another person keeps its session and gets 401."""
    return deliver(await _auth.claim_handoff(body, call), response)


@router.post("/auth/password/change", operation_id="core_auth_password_change")
@hk_route(permission=None, tx=TxMode.READ, personal=True)
async def change_password(body: PasswordChange, call: Call, response: Response) -> SessionIssued:
    """Set a new password. Every other session ends and this one gets a new token."""
    return deliver(await _auth.change_password(body, call), response)


@router.post("/auth/password/reset", operation_id="core_auth_password_reset", status_code=status.HTTP_204_NO_CONTENT)
@hk_route(permission=None, tx=TxMode.READ, public=True)
async def reset_password(body: PasswordReset, call: Call) -> None:
    """Set a password with an SMS code, or with the token of a login that answered `password_change_required`. Every
    session ends; sign in again afterwards."""
    await _auth.reset_password(body, call)


@router.post("/auth/totp", operation_id="core_auth_totp_enroll")
@hk_route(permission=None, tx=TxMode.READ, personal=True)
async def enroll_totp(body: TotpEnroll, call: Call) -> TotpEnrollment:
    """Start with an authenticator app. It counts as a second factor after `/auth/totp/confirm`."""
    return await _auth.enroll_totp(body, call)


@router.post("/auth/totp/confirm", operation_id="core_auth_totp_confirm")
@hk_route(permission=None, tx=TxMode.READ, personal=True)
async def confirm_totp(body: TotpConfirm, call: Call, response: Response) -> TotpConfirmed:
    """Prove the app shows the right code. The answer holds the recovery codes, once."""
    result = await _auth.confirm_totp(body, call)
    return result.model_copy(update={"session": deliver(result.session, response)})


@router.delete("/auth/totp", operation_id="core_auth_totp_disable", status_code=status.HTTP_204_NO_CONTENT)
@hk_route(permission=None, tx=TxMode.READ, personal=True)
async def disable_totp(call: Call) -> None:
    """Turn the authenticator app off. Needs its code, or a recovery code, within the last 15 minutes."""
    await _auth.disable_totp(call)


@router.post("/auth/recovery-codes", operation_id="core_auth_recovery_codes")
@hk_route(permission=None, tx=TxMode.READ, personal=True)
async def new_recovery_codes(call: Call) -> RecoveryCodes:
    """Ten new recovery codes. The old ones stop working. Needs an authenticator code within the last 15 minutes."""
    return await _auth.new_recovery_codes(call)
