"""ادعای ورود پشتیبانی: امضا پیش از محتوا، یک گیرنده، عمر کوتاه (INV-IMP-03؛ ADR 0018)."""

from __future__ import annotations

import json
from base64 import urlsafe_b64decode, urlsafe_b64encode
from datetime import timedelta
from typing import Any

import pytest
from tests.support.clock import FrozenClock
from tests.support.signing import Authority
from tests.support.tenancy import ControlDesk, MemoryKeyrings
from tests.support.tenants import SeedTenant

from hesabketab.contracts.control.v1 import SupportAssertion
from hesabketab.core.infra.support_assertion import MAX_ASSERTION, SupportAssertions
from hesabketab.kernel.context import TenantRef, TenantStatus
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.security.signing import Keyring, Refusal, SigningPurpose, UntrustedDocumentError
from hesabketab.kernel.time.clock import SystemClock

pytestmark = pytest.mark.inv("INV-IMP-03")
DESK = ControlDesk()
CELL = "local"


@pytest.fixture
def tenant() -> SeedTenant:
    ref = TenantRef(uuid7(), "alborz", CELL, TenantStatus.ACTIVE)
    return SeedTenant(ref=ref, owner=None, company_id=uuid7(), branch_id=uuid7())  # type: ignore[arg-type]


def reader(authority: Authority | None = None, **keyring: Any) -> SupportAssertions:
    return SupportAssertions(MemoryKeyrings((authority or DESK.authority).keyring(**keyring)))


def refused(tenant: SeedTenant, assertion: str, by: SupportAssertions | None = None, cell: str = CELL) -> Refusal:
    with pytest.raises(UntrustedDocumentError) as error:
        (by or reader()).open(assertion, tenant_id=tenant.id, cell_id=cell)
    return error.value.reason


def test_a_right_assertion_is_read(tenant: SeedTenant) -> None:
    grant = uuid7()
    claims = reader().open(DESK.assertion(tenant, grant, max_minutes=45), tenant_id=tenant.id, cell_id=CELL)
    assert isinstance(claims, SupportAssertion)
    assert (claims.grant_id, claims.max_minutes, claims.mode) == (grant, 45, "read_only")


def test_the_content_is_not_read_before_the_signature(tenant: SeedTenant) -> None:
    head, _, signature = DESK.assertion(tenant, uuid7()).split(".")
    broken = urlsafe_b64encode(b"{not json").decode().rstrip("=")
    assert refused(tenant, f"{head}.{broken}.{signature}") is Refusal.BAD_SIGNATURE


def test_one_changed_claim_breaks_the_signature(tenant: SeedTenant) -> None:
    head, body, signature = DESK.assertion(tenant, uuid7()).split(".")
    claims = json.loads(urlsafe_b64decode(body + "=="))
    claims["mode"] = "read_write"
    altered = urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    assert refused(tenant, f"{head}.{altered}.{signature}") is Refusal.BAD_SIGNATURE


def test_only_a_control_key_of_our_own_keyring_signs(tenant: SeedTenant) -> None:
    assert refused(tenant, DESK.assertion(tenant, uuid7(), purpose=SigningPurpose.EXPORT)) is Refusal.WRONG_PURPOSE
    stranger = ControlDesk(Authority())
    assert refused(tenant, stranger.assertion(tenant, uuid7())) is Refusal.BAD_SIGNATURE
    unknown = DESK.assertion(tenant, uuid7(), header={"kid": "control-2099-z"})
    assert refused(tenant, unknown) is Refusal.UNKNOWN_KEY
    revoked = reader(version=2, revoked=[DESK.authority.online[SigningPurpose.CONTROL].kid])
    assert refused(tenant, DESK.assertion(tenant, uuid7()), revoked) is Refusal.REVOKED


def test_an_installation_without_a_keyring_trusts_nobody(tenant: SeedTenant) -> None:
    class Empty(MemoryKeyrings):
        def load(self) -> Keyring | None:  # type: ignore[explicit-override]
            return None

    empty = SupportAssertions(Empty(DESK.authority.keyring()))
    assert refused(tenant, DESK.assertion(tenant, uuid7()), empty) is Refusal.UNKNOWN_KEY


@pytest.mark.parametrize(
    ("header", "reason"),
    [
        ({"alg": "none"}, Refusal.WRONG_KIND),
        ({"alg": "HS256"}, Refusal.WRONG_KIND),
        ({"typ": "JWT"}, Refusal.WRONG_KIND),
        ({"crit": ["b64"], "b64": False}, Refusal.MALFORMED),
        ({"jwk": {"kty": "OKP"}}, Refusal.MALFORMED),
    ],
)
def test_the_sender_does_not_choose_how_it_is_checked(
    tenant: SeedTenant, header: dict[str, Any], reason: Refusal
) -> None:
    assert refused(tenant, DESK.assertion(tenant, uuid7(), header=header)) is reason


def test_another_workspace_or_cell_does_not_take_it(tenant: SeedTenant) -> None:
    assert refused(tenant, DESK.assertion(tenant, uuid7(), tenant_id=str(uuid7()))) is Refusal.WRONG_TARGET
    assert refused(tenant, DESK.assertion(tenant, uuid7()), cell="cell-ir-2") is Refusal.WRONG_TARGET
    assert refused(tenant, DESK.assertion(tenant, uuid7(), aud="cell-ir-2")) is Refusal.WRONG_TARGET


def test_an_assertion_lives_for_one_minute(tenant: SeedTenant) -> None:
    now = SystemClock().now()
    issued = int(now.timestamp())
    assertion = DESK.assertion(tenant, uuid7(), iat=issued, exp=issued + 60, staff_mfa_at=issued - 60)
    keyrings = MemoryKeyrings(DESK.authority.keyring())

    def at(seconds: float) -> SupportAssertions:
        return SupportAssertions(keyrings, FrozenClock(now + timedelta(seconds=seconds)))

    assert at(80).open(assertion, tenant_id=tenant.id, cell_id=CELL).max_minutes == 30
    assert refused(tenant, assertion, at(91)) is Refusal.EXPIRED
    assert refused(tenant, assertion, at(-32)) is Refusal.NOT_YET_VALID
    long = DESK.assertion(tenant, uuid7(), iat=issued, exp=issued + 61)
    assert refused(tenant, long) is Refusal.MALFORMED
    assert refused(tenant, DESK.assertion(tenant, uuid7(), exp=issued - 5)) is Refusal.MALFORMED


def test_the_staff_member_gave_a_second_factor_just_now(tenant: SeedTenant) -> None:
    issued = int(SystemClock().now().timestamp())
    stale = DESK.assertion(tenant, uuid7(), iat=issued, exp=issued + 60, staff_mfa_at=issued - 901)
    assert refused(tenant, stale) is Refusal.EXPIRED
    ahead = DESK.assertion(tenant, uuid7(), iat=issued, exp=issued + 60, staff_mfa_at=issued + 5)
    assert refused(tenant, ahead) is Refusal.EXPIRED


@pytest.mark.parametrize(
    "claims",
    [
        {"reason": "کوتاه"},
        {"reason": "          کوتاه          "},
        {"ticket_ref": " "},
        {"max_minutes": 481},
        {"max_minutes": "30"},
        {"iss": "someone"},
        {"mode": "admin"},
        {"staff_name": ""},
    ],
)
def test_a_signed_assertion_without_a_reason_or_a_ticket_is_refused(tenant: SeedTenant, claims: dict[str, Any]) -> None:
    assert refused(tenant, DESK.assertion(tenant, uuid7(), **claims)) is Refusal.MALFORMED


@pytest.mark.parametrize(
    "text", ["", "a.b", "a.b.c.d", "a.b.c", "e30.e30.", "۱.۲.۳", " a.b.c", "a.b.c\n", "A" * MAX_ASSERTION + ".a.a"]
)
def test_other_texts_are_refused_quietly(tenant: SeedTenant, text: str) -> None:
    assert refused(tenant, text) is Refusal.MALFORMED
