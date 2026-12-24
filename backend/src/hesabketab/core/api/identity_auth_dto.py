"""ورودی و خروجی مسیرهای `/auth` (۰۲ §۵.۲، §۶)."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, SecretStr, model_validator

from hesabketab.contracts.dto import Dto
from hesabketab.core.domain.identity_names import DisplayName
from hesabketab.core.domain.identity_policy import MAX_PASSWORD, SecondFactor
from hesabketab.kernel.context import Principal, RequestContext, TenantRef

__all__ = [
    "AuthCall",
    "DeviceChallenge",
    "DeviceChallengeRequest",
    "DeviceChallengeResponse",
    "DeviceTokenIssued",
    "HandoffClaim",
    "InvitationAccept",
    "InvitationAccepted",
    "LoginResult",
    "MfaVerify",
    "OtpChallengeRef",
    "OtpRequest",
    "OtpVerify",
    "PasswordChange",
    "PasswordLogin",
    "PasswordReset",
    "PinLogin",
    "RecoveryCodes",
    "SessionIssued",
    "TenantSwitch",
    "TenantSwitched",
    "TotpConfirm",
    "TotpConfirmed",
    "TotpEnroll",
    "TotpEnrollment",
]

Password = Annotated[SecretStr, Field(min_length=1, max_length=MAX_PASSWORD)]
Code = Annotated[SecretStr, Field(min_length=1, max_length=40)]
Ticket = Annotated[str, Field(min_length=1, max_length=1000)]
Token = Annotated[str, Field(min_length=1, max_length=100)]


@dataclass(frozen=True, slots=True)
class AuthCall:
    """آنچه لبه دربارهٔ یک درخواست `/auth` می‌داند. مستأجر میزبان جداست، چون کاربری که هنوز وارد نشده یا عضو نیست زمینهٔ
    مستأجر ندارد."""

    ctx: RequestContext
    host: TenantRef
    token: str | None = field(default=None, repr=False)  # توکن نشستی که با درخواست آمده است

    def as_user(self, user_id: UUID, tenant: TenantRef | None = None) -> RequestContext:
        """زمینهٔ تراکنش با هویت کاربری که گواهی‌اش سنجیده می‌شود؛ RLS همان کاربر را می‌بیند و نه بیشتر."""
        return self._acting(Principal("user", user_id), tenant)

    def as_device(self, device_id: UUID) -> RequestContext:
        """دستگاه مستأجر میزبان؛ کاربری در کار نیست."""
        return self._acting(Principal("device", None, device_id=device_id), self.host)

    def anonymous(self, tenant: TenantRef | None = None) -> RequestContext:
        return self._acting(Principal("anonymous", None), tenant)

    def _acting(self, principal: Principal, tenant: TenantRef | None) -> RequestContext:
        return replace(
            self.ctx,
            tenant=tenant,
            principal=principal,
            session_id=None,
            mfa_at=None,
            api_key_permissions=None,
            impersonation=None,
        )


class SessionIssued(Dto):
    """نشست تازه یا چرخیده. مرورگر توکن را فقط در کوکی `HttpOnly` می‌گیرد و `access_token` برایش null است."""

    id: UUID
    user_id: UUID
    tenant_id: UUID | None
    client_kind: str = Field(description="App the session was opened with. It never changes.")
    access_token: str | None = Field(description="Only for native apps. A browser gets the token in its cookie.")
    expires_at: datetime = Field(description="Absolute end of the session, whatever the activity.")
    idle_timeout_seconds: int
    mfa_pending: bool = Field(
        description="A second factor is required. Until it is given only `/auth/*` and `/me*` work."
    )
    mfa_methods: list[SecondFactor] = Field(
        description="Factors this account can give now. Empty with `mfa_pending`: enrol an authenticator app."
    )


class LoginResult(Dto):
    status: Literal["ok", "mfa_required", "password_change_required"]
    session: SessionIssued | None = None
    mfa_token: str | None = Field(
        default=None,
        description="For five minutes: `mfa_required` ← `/auth/mfa/verify`, `password_change_required` ← "
        "`/auth/password/reset`.",
    )
    mfa_methods: list[SecondFactor] = Field(default_factory=list)


class PasswordLogin(Dto):
    login: str = Field(min_length=1, max_length=254, description="Mobile number, e-mail address or user name.")
    password: Password


class OtpRequest(Dto):
    """`login` و `password_reset` شماره می‌خواهند، `mfa` همان `mfa_token` (یا نشست باز) و `invitation` توکن دعوت."""

    purpose: Literal["login", "password_reset", "mfa", "invitation"]
    phone: str | None = Field(default=None, max_length=40, examples=["09121234567"])
    token: Ticket | None = Field(default=None, description="`mfa_token`, or the token of the invitation link.")

    @model_validator(mode="after")
    def _one_subject(self) -> Self:
        needs_phone = self.purpose in {"login", "password_reset"}
        if needs_phone != (self.phone is not None) or (needs_phone and self.token is not None):
            raise ValueError("phone is for login and password_reset only")
        if self.purpose == "invitation" and self.token is None:
            raise ValueError("token is required")
        return self


class OtpChallengeRef(Dto):
    """پاسخ برای شمارهٔ ثبت‌شده و ثبت‌نشده یکی است."""

    challenge: str
    expires_in: int = Field(description="Seconds until the code expires.")


class OtpVerify(Dto):
    challenge: Ticket
    code: Code


class MfaVerify(Dto):
    """بی `mfa_token` تأیید دوبارهٔ نشست باز است (پیش از کارهای حساس)."""

    mfa_token: Ticket | None = None
    method: SecondFactor
    code: Password = Field(description="Authenticator, recovery or SMS code; the password for `password`.")
    challenge: Ticket | None = Field(default=None, description="From `/auth/otp/request`; only for `otp_sms`.")

    @model_validator(mode="after")
    def _challenge_for_sms(self) -> Self:
        if (self.method == "otp_sms") != (self.challenge is not None):
            raise ValueError("challenge is for otp_sms only")
        return self


class PasswordChange(Dto):
    old_password: Password | None = Field(default=None, description="Omit only when the account has no password.")
    new_password: Password


class PasswordReset(Dto):
    """یا `challenge` و `code` پیامکی، یا `mfa_token` ورودی که `password_change_required` گرفته است."""

    challenge: Ticket | None = None
    code: Code | None = None
    mfa_token: Ticket | None = None
    new_password: Password

    @model_validator(mode="after")
    def _one_proof(self) -> Self:
        by_code = self.challenge is not None and self.code is not None
        if by_code == (self.mfa_token is not None) or (self.challenge is None) != (self.code is None):
            raise ValueError("give either challenge and code, or mfa_token")
        return self


class TotpEnroll(Dto):
    password: Password | None = Field(default=None, description="Required when the account has a password.")


class TotpEnrollment(Dto):
    secret: str = Field(description="Base32, to type into the authenticator app. Shown once.")
    uri: str = Field(description="`otpauth://` address for the QR code.")


class TotpConfirm(Dto):
    code: Code


class RecoveryCodes(Dto):
    recovery_codes: list[str] = Field(description="Each works once. Shown once.")


class TotpConfirmed(RecoveryCodes):
    session: SessionIssued


class TenantSwitch(Dto):
    tenant_id: UUID


class TenantSwitched(Dto):
    """`ok`: همین میزبان، نشست چرخید. `handoff`: برنامه `handoff_token` را تا ۶۰ ثانیه به میزبان مقصد می‌دهد."""

    status: Literal["ok", "handoff"]
    tenant_id: UUID
    host: str | None = Field(description="Host name of the target workspace; null when it is not configured.")
    session: SessionIssued | None = None
    handoff_token: str | None = None
    expires_in: int | None = None


class HandoffClaim(Dto):
    handoff_token: Token


class InvitationAccept(Dto):
    token: Token = Field(description="The part after `#` in the invitation link.")
    display_name: DisplayName | None = Field(
        default=None,
        description="Your own name. Required when an invitation created your account and you have not joined any "
        "workspace yet: until then it carries the name somebody else typed. Ignored otherwise; see `PATCH /me`.",
    )


class InvitationAccepted(Dto):
    membership_id: UUID
    session: SessionIssued


class DeviceChallengeRequest(Dto):
    device_id: UUID


class DeviceChallenge(Dto):
    challenge: str = Field(
        description="Sign the ASCII bytes of `hk-device-login-v1:` followed by this text with the device key."
    )
    expires_in: int


class DeviceChallengeResponse(Dto):
    challenge: Ticket
    signature: str = Field(
        max_length=200,
        description="base64url. Ed25519: 64 bytes. ECDSA P-256 with SHA-256: DER, or the 64 bytes of WebCrypto.",
    )


class DeviceTokenIssued(Dto):
    device_token: str
    expires_at: datetime


class PinLogin(Dto):
    membership_id: UUID
    pin: SecretStr = Field(min_length=1, max_length=20)
