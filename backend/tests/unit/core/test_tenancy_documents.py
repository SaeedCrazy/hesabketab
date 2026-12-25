"""سند کانال کنترل: امضا پیش از خواندن محتوا؛ سند دستکاری‌شده، کلید نادرست و سند جای سند دیگر رد می‌شود (INV-TEN-10)."""

from __future__ import annotations

from base64 import b64encode
from datetime import timedelta
from hashlib import sha256

import pytest
from tests.support.clock import FrozenClock
from tests.support.signing import Authority
from tests.support.tenancy import ControlDesk, MemoryKeyrings

from hesabketab.contracts.control import SignedDoc, TenantDesiredState, TenantProvisionCommand
from hesabketab.core.infra import tenancy_documents
from hesabketab.core.infra.tenancy_documents import CLOCK_SKEW, ControlDocuments, parse_signed
from hesabketab.kernel.canonical import jcs
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.security.signing import Refusal, SigningPurpose, UntrustedDocumentError
from hesabketab.kernel.time.clock import SystemClock

pytestmark = pytest.mark.inv("INV-TEN-10")


@pytest.fixture
def desk() -> ControlDesk:
    return ControlDesk()


def _signed(desk: ControlDesk) -> SignedDoc:
    return desk.sign(desk.state(uuid7(), "alborz"))


def _refused(desk: ControlDesk, doc: SignedDoc, documents: ControlDocuments | None = None) -> Refusal:
    with pytest.raises(UntrustedDocumentError) as refused:
        (documents or desk.documents()).open(doc, TenantDesiredState)
    return refused.value.reason


def test_a_genuine_document_opens_with_the_exact_signed_text(desk: ControlDesk) -> None:
    state = desk.state(uuid7(), "alborz", credit={"credit.sms_parts": 500})
    doc = parse_signed(desk.sign(state).model_dump_json().encode())
    assert desk.documents().open(doc, TenantDesiredState) == state


def test_altered_text_is_refused_even_with_a_matching_digest(desk: ControlDesk) -> None:
    doc = _signed(desk)
    body = doc.body.replace('"status":"active"', '"status":"suspended"')
    altered = doc.model_copy(update={"body": body, "sha256": sha256(body.encode()).hexdigest()})
    assert _refused(desk, altered) is Refusal.BAD_SIGNATURE


def test_nothing_is_parsed_before_the_signature(desk: ControlDesk, monkeypatch: pytest.MonkeyPatch) -> None:
    doc = _signed(desk).model_copy(update={"body": "{" * 100_000})
    monkeypatch.setattr(tenancy_documents, "strict_json", lambda _: pytest.fail("the text was read first"))
    assert _refused(desk, doc) is Refusal.BAD_SIGNATURE


def test_a_wrong_digest_is_refused(desk: ControlDesk) -> None:
    assert _refused(desk, _signed(desk).model_copy(update={"sha256": "0" * 64})) is Refusal.CONTENT_MISMATCH


@pytest.mark.parametrize("change", [{"version": 9}, {"format": "hkprovision/1"}])
def test_the_envelope_must_name_the_document_inside(desk: ControlDesk, change: dict[str, object]) -> None:
    doc = _signed(desk).model_copy(update=change)
    expected = Refusal.CONTENT_MISMATCH if "version" in change else Refusal.WRONG_KIND
    assert _refused(desk, doc) is expected


def test_one_document_cannot_stand_for_another_kind(desk: ControlDesk) -> None:
    """فرمان ساخت با پاکت حالت مطلوب: امضا درست است ولی متن سند دیگری است."""
    doc = desk.sign(desk.command()).model_copy(update={"format": TenantDesiredState.FORMAT})
    assert _refused(desk, doc) is Refusal.CONTENT_MISMATCH


def test_a_key_of_another_purpose_does_not_sign_control_documents(desk: ControlDesk) -> None:
    doc = desk.sign(desk.state(uuid7(), "alborz"), purpose=SigningPurpose.EXPORT)
    assert _refused(desk, doc) is Refusal.WRONG_PURPOSE


def test_a_key_of_another_authority_is_unknown_or_does_not_match(desk: ControlDesk) -> None:
    doc = ControlDesk(Authority()).sign(desk.state(uuid7(), "alborz"))
    assert _refused(desk, doc) is Refusal.BAD_SIGNATURE
    assert _refused(desk, doc.model_copy(update={"kid": "control-other"})) is Refusal.UNKNOWN_KEY


def test_a_revoked_key_opens_nothing_even_documents_from_before_its_loss(desk: ControlDesk) -> None:
    kid = desk.authority.online[SigningPurpose.CONTROL].kid
    documents = ControlDocuments(MemoryKeyrings(desk.authority.keyring(revoked=[kid])))
    assert _refused(desk, _signed(desk), documents) is Refusal.REVOKED


def test_key_validity_is_judged_when_the_document_was_made(desk: ControlDesk) -> None:
    """آخرین نمای سالم پس از پایان عمر کلید هم باید کار کند؛ ولی سندی با تاریخ بیرون از بازه پذیرفته نیست."""
    clock = FrozenClock(SystemClock().now() + timedelta(days=900))
    doc = _signed(desk)
    assert desk.documents(clock).open(doc, TenantDesiredState).version == 1
    late = SystemClock().now() + timedelta(days=890)
    after_expiry = desk.sign(desk.state(uuid7(), "alborz", issued_at=late, effective_at=late))
    assert _refused(desk, after_expiry, desk.documents(clock)) is Refusal.EXPIRED


def test_a_document_from_the_future_is_refused_beyond_clock_skew(desk: ControlDesk) -> None:
    now = SystemClock().now()
    clock = FrozenClock(now)
    near, far = now + CLOCK_SKEW - timedelta(seconds=1), now + CLOCK_SKEW + timedelta(seconds=1)
    soon = desk.documents(clock).open(desk.sign(desk.state(uuid7(), "alborz", issued_at=near)), TenantDesiredState)
    assert soon.issued_at == near
    ahead = desk.sign(desk.state(uuid7(), "alborz", issued_at=far))
    assert _refused(desk, ahead, desk.documents(clock)) is Refusal.NOT_YET_VALID


def test_without_a_keyring_nothing_opens(desk: ControlDesk) -> None:
    assert _refused(desk, _signed(desk), ControlDocuments(MemoryKeyrings(None))) is Refusal.UNKNOWN_KEY


def test_a_newer_field_is_ignored_but_a_wrong_value_is_not(desk: ControlDesk) -> None:
    body = desk.state(uuid7(), "alborz").model_dump(mode="json")
    newer = desk.sign(body | {"greeting": "سلام"})
    assert desk.documents().open(newer, TenantDesiredState).slug == "alborz"
    assert _refused(desk, desk.sign(body | {"status": "frozen"})) is Refusal.MALFORMED


def test_the_refusal_names_the_field_and_never_its_value(desk: ControlDesk) -> None:
    body = desk.command().model_dump(mode="json") | {"owner_mobile": "+15550100"}
    with pytest.raises(UntrustedDocumentError) as refused:
        desk.documents().open(desk.sign(body), TenantProvisionCommand)
    assert "owner_mobile" in str(refused.value)
    assert "15550100" not in str(refused.value)


@pytest.mark.parametrize("slug", ["admin", "www", "hk-x", "xn-abc", "A-b", "-a", "a"])
def test_a_reserved_or_malformed_host_name_is_not_a_command(desk: ControlDesk, slug: str) -> None:
    body = desk.command().model_dump(mode="json") | {"slug": slug}
    with pytest.raises(UntrustedDocumentError) as refused:
        desk.documents().open(desk.sign(body), TenantProvisionCommand)
    assert refused.value.reason is Refusal.MALFORMED


@pytest.mark.parametrize("raw", [b"", b"[]", b'{"format":"hkstate/1"}', b'{"a":1,"a":2}', b"\xff\xfe"])
def test_a_damaged_envelope_is_malformed(raw: bytes) -> None:
    with pytest.raises(UntrustedDocumentError) as refused:
        parse_signed(raw)
    assert refused.value.reason is Refusal.MALFORMED


def test_a_keyring_that_travels_with_the_documents_is_checked_by_the_roots(desk: ControlDesk) -> None:
    keyrings = MemoryKeyrings(desk.authority.keyring())
    documents = ControlDocuments(keyrings)
    document = desk.authority.document(2)

    def bundle(signatures: bytes) -> bytes:
        return jcs({"keyring": b64encode(document).decode(), "signatures": b64encode(signatures).decode()})

    with pytest.raises(UntrustedDocumentError) as refused:
        documents.trust(bundle(desk.authority.signatures(document, ["root-1"])))
    assert refused.value.reason is Refusal.TOO_FEW_ROOTS
    assert keyrings.current is not None
    assert keyrings.current.version == 1
    assert documents.trust(bundle(desk.authority.signatures(document))).version == 2
    with pytest.raises(UntrustedDocumentError):
        documents.trust(b'{"keyring": 5}')
