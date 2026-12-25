"""صفحهٔ کنترل حداقلی: ساختن سند، پوشهٔ سندها، امضا و پروندهٔ کلید (ADR 0018)."""

from __future__ import annotations

import json
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from tests.support.clock import FrozenClock
from tests.support.signing import Authority
from tests.support.tenancy import PLACEMENT, ControlDesk

from hesabketab.contracts.control import SignedDoc, TenantDesiredState
from hesabketab.contracts.control.v1 import EntitlementView, RouteEntry, SupportPolicy
from hesabketab.kernel.security.roots import read_roots
from hesabketab.kernel.security.signers import FileSigner, SigningKeyError, write_signing_key
from hesabketab.kernel.security.signing import FileKeyringStore, SigningPurpose, UntrustedDocumentError
from hesabketab.platform.api.control_min import (
    ControlDocumentError,
    ControlFolder,
    DesiredStateBuilder,
    KeyedDocumentSigner,
    RoutingSnapshotBuilder,
    StateChange,
    TenantIdentity,
    development_chain,
)
from hesabketab.platform.infra.signing import body_bytes

NOW = datetime(2027, 3, 20, 20, 30, tzinfo=UTC)  # نیمه‌شب تهران، نخستین روز سال نو


@pytest.fixture
def states() -> DesiredStateBuilder:
    return DesiredStateBuilder(FrozenClock(NOW))


def first(states: DesiredStateBuilder, tenant_id: UUID | None = None) -> TenantDesiredState:
    return states.next(None, StateChange(identity=TenantIdentity(tenant_id or uuid4(), "alborz", PLACEMENT)))


def limit(key: str, value: int | None) -> EntitlementView:
    return EntitlementView(key=key, limit=value)


def test_a_document_is_complete_and_its_version_grows_by_one(states: DesiredStateBuilder) -> None:
    one = first(states)
    assert (one.version, one.status, one.effective_at) == (1, "active", NOW)
    two = states.next(
        one,
        StateChange(
            entitlements=(limit("core.companies", 3), limit("core.branches", 5)),
            credit={"credit.sms_parts": 5000},
            modules=frozenset({"ledger"}),
            flags={"new_reports": True},
            support=SupportPolicy(max_grant_hours=24),
        ),
    )
    three = states.next(
        two, StateChange(status="read_only", status_reason="unpaid", entitlements=(limit("core.companies", 1),))
    )
    assert (two.version, three.version) == (2, 3)
    assert {e.key: e.limit for e in three.entitlements} == {"core.companies": 1, "core.branches": 5}
    assert (three.credit, three.modules, three.flags) == (two.credit, two.modules, two.flags)
    assert (three.support, three.status_reason) == (two.support, "unpaid")
    four = states.next(three, StateChange(status="active", dropped=frozenset({"core.branches"})))
    assert (four.status, four.status_reason) == ("active", None)
    assert [e.key for e in four.entitlements] == ["core.companies"]
    assert (four.tenant_id, four.slug, four.placement) == (one.tenant_id, one.slug, one.placement)


def test_a_change_the_previous_document_forbids_is_not_signed(states: DesiredStateBuilder) -> None:
    with pytest.raises(ControlDocumentError, match="first document"):
        states.next(None, StateChange(status="active"))
    one = first(states)
    with pytest.raises(ControlDocumentError, match="fixed by the first document"):
        states.next(one, StateChange(identity=TenantIdentity(uuid4(), "other", PLACEMENT)))
    credited = states.next(one, StateChange(credit={"credit.sms_parts": 100}))
    with pytest.raises(ControlDocumentError, match="running total"):
        states.next(credited, StateChange(credit={"credit.sms_parts": 99}))
    archived = states.next(one, StateChange(status="archived"))
    with pytest.raises(ControlDocumentError, match="no next state"):
        states.next(archived, StateChange(status="active"))


def test_a_scheduled_change_never_starts_early_with_the_next_document(states: DesiredStateBuilder) -> None:
    """سند کامل است: تعلیق دهم دی نباید همراه خرید امروز همین حالا اجرا شود."""
    later = NOW + timedelta(days=10)
    one = first(states)
    two = states.next(one, StateChange(status="suspended", status_reason="unpaid", effective_at=later))
    bought = StateChange(credit={"credit.sms_parts": 500})
    with pytest.raises(ControlDocumentError, match=r"version 2 takes effect at 2027-03-30T20:30:00"):
        states.next(two, bought)
    with pytest.raises(ControlDocumentError, match="bring it forward"):
        states.next(two, StateChange(status="read_only", effective_at=later - timedelta(seconds=1)))
    after = states.next(two, StateChange(credit={"credit.sms_parts": 500}, effective_at=later))
    assert (after.version, after.status, after.effective_at) == (3, "suspended", later)
    instead = states.next(one, bought, issued=two.version)  # جای سند زمان‌دار را می‌گیرد
    assert (instead.version, instead.status, instead.effective_at) == (3, "active", NOW)
    assert instead.credit == {"credit.sms_parts": 500}


def test_a_routing_snapshot_never_gives_two_names_to_one_tenant() -> None:
    builder, tenant = RoutingSnapshotBuilder(FrozenClock(NOW)), uuid4()
    entry = RouteEntry(tenant_id=tenant, cell_id="local", status="active")
    one = builder.next(None, {"alborz": entry})
    assert (one.version, builder.next(one, {}).version, one.generated_at) == (1, 2, NOW)
    with pytest.raises(ControlDocumentError, match="two host names"):
        builder.next(one, {"alborz": entry, "damavand": entry})


def test_the_folder_never_replaces_a_document(tmp_path: Path, states: DesiredStateBuilder) -> None:
    desk, folder = ControlDesk(), ControlFolder(tmp_path)
    one = first(states)
    folder.add_state("alborz", desk.sign(one))
    with pytest.raises(ControlDocumentError, match="another change was made first"):
        folder.add_state("alborz", desk.sign(one))
    two = states.next(folder.latest_state("alborz"), StateChange(status="suspended"))
    folder.add_state("alborz", desk.sign(two))
    assert folder.latest_state("alborz") == two
    assert folder.latest_state("damavand") is None
    command = desk.command(slug="damavand")
    folder.add_command(str(command.command_id), desk.sign(command))
    assert folder.command("damavand") == command
    assert {slug: entry.status for slug, entry in folder.route_entries(NOW).items()} == {
        "alborz": "suspended",
        "damavand": "provisioning",
    }


def test_the_folder_knows_what_is_in_force_now(tmp_path: Path, states: DesiredStateBuilder) -> None:
    """نمای مسیریابی وضعیت همین لحظه را می‌گوید؛ وگرنه کسب‌وکار پیش از زمان تعلیق بسته می‌شد."""
    desk, folder, later = ControlDesk(), ControlFolder(tmp_path), NOW + timedelta(days=10)
    one = first(states)
    two = states.next(one, StateChange(status="suspended", effective_at=later))
    for state in (one, two):
        folder.add_state("alborz", desk.sign(state))
    assert folder.latest_state("alborz") == two
    assert folder.state_at("alborz", NOW) == one
    assert folder.state_at("alborz", later) == two
    assert folder.route_entries(NOW)["alborz"].status == "active"
    assert folder.route_entries(later)["alborz"].status == "suspended"
    alone = first(states).model_copy(update={"slug": "damavand", "effective_at": later})
    folder.add_state("damavand", desk.sign(alone))
    assert folder.state_at("damavand", NOW) is None
    assert "damavand" not in folder.route_entries(NOW)


def test_versions_sort_by_number_and_strange_files_are_ignored(tmp_path: Path, states: DesiredStateBuilder) -> None:
    desk, folder = ControlDesk(), ControlFolder(tmp_path)
    state = first(states).model_copy(update={"version": 9})
    for version in (9, 10, 100):
        folder.add_state("alborz", desk.sign(state.model_copy(update={"version": version})))
    (tmp_path / "states" / "alborz.99999999.json.bak").write_text("{")
    (tmp_path / "states" / "ALBORZ.00000999.json").write_text("{")
    latest = folder.latest_state("alborz")
    assert latest is not None
    assert latest.version == 100


def test_a_signer_uses_only_the_key_of_the_purpose(states: DesiredStateBuilder) -> None:
    control = FileSigner.generate("dev-control-9", SigningPurpose.CONTROL)
    signer = KeyedDocumentSigner([control])
    body = body_bytes(first(states))
    signed = signer.sign(body, SigningPurpose.CONTROL)
    assert (signed.kid, signed.body.encode(), signed.version) == ("dev-control-9", body, 1)
    with pytest.raises(LookupError, match="no signing key for export"):
        signer.sign(body, SigningPurpose.EXPORT)


def test_the_development_chain_opens_with_its_own_roots_only(tmp_path: Path, states: DesiredStateBuilder) -> None:
    chain = development_chain()
    (tmp_path / "roots.json").write_bytes(chain.roots)
    (tmp_path / "keyring.json").write_bytes(chain.keyring)
    roots = read_roots(tmp_path / "roots.json")
    keyring = FileKeyringStore(tmp_path / "keyring.json", roots=roots, allow_development=True).load()
    assert keyring is not None
    with pytest.raises(UntrustedDocumentError):  # نصب واقعی هیچ کلید dev- نمی‌پذیرد
        FileKeyringStore(tmp_path / "keyring.json", roots=roots).load()
    assert {signer.purpose for signer in chain.signers} == {
        SigningPurpose.CONTROL, SigningPurpose.EXPORT, SigningPurpose.RULES,
    }  # fmt: skip
    for signer in chain.signers:
        assert signer.public in {key.public for key in keyring.keys.values()}
    assert all(name.startswith("dev-") for name in (*(r.name for r in roots), *(s.kid for s in chain.signers)))


# ---------------------------------------------------------------- پروندهٔ کلید


@pytest.mark.inv("INV-SEC-02")
def test_a_signing_key_is_private_and_never_printed(tmp_path: Path) -> None:
    signer = FileSigner.generate("control-2027-1", SigningPurpose.CONTROL)
    path = tmp_path / "keys" / "control-2027-1.key"
    write_signing_key(path, signer)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    seed = json.loads(path.read_text())["seed"]
    assert seed not in repr(signer)
    assert "PrivateKey" not in repr(signer)
    with pytest.raises(FileExistsError):
        write_signing_key(path, FileSigner.generate("other", SigningPurpose.CONTROL))
    again = FileSigner.load(path, purpose=SigningPurpose.CONTROL)
    assert (again.kid, again.public) == (signer.kid, signer.public)
    with pytest.raises(SigningKeyError, match="signs control documents, not export"):
        FileSigner.load(path, purpose=SigningPurpose.EXPORT)
    path.chmod(0o640)
    with pytest.raises(SigningKeyError, match="readable by others"):
        FileSigner.load(path, purpose=SigningPurpose.CONTROL)


@pytest.mark.parametrize(
    "content", [b"", b"[]", b"{}", b'{"alg":"RSA","kid":"a","purpose":"control","seed":""}', b"\xff\xfe"]
)
def test_a_broken_key_file_says_only_its_path(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "x.key"
    path.write_bytes(content)
    path.chmod(0o600)
    with pytest.raises(SigningKeyError, match=r"x\.key is not a signing key file"):
        FileSigner.load(path, purpose=SigningPurpose.CONTROL)
    short = {"alg": "Ed25519", "kid": "a", "purpose": "control", "seed": "abcd" * 4}
    path.write_text(json.dumps(short))
    with pytest.raises(SigningKeyError) as failure:
        FileSigner.load(path, purpose=SigningPurpose.CONTROL)
    assert short["seed"] not in str(failure.value)


def test_documents_of_the_folder_pass_the_check_of_the_cell(states: DesiredStateBuilder) -> None:
    """سازنده و خواننده یک قرارداد دارند: سند ساخته‌شدهٔ صفحهٔ کنترل همان است که سلول باز می‌کند."""
    authority = Authority()
    desk = ControlDesk(authority)
    one = first(states)
    document = SignedDoc.model_validate_json(desk.sign(one).model_dump_json())
    opened = desk.documents(FrozenClock(NOW + timedelta(minutes=1))).open(document, TenantDesiredState)
    assert opened == one
