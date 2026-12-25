"""`hk control`: ساختن و امضای سندها بی پیکربندی و بی پایگاه داده (ADR 0018)."""

from __future__ import annotations

import json
import stat
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hesabketab.cli import app
from hesabketab.cli._base import EXIT_CONFIG
from hesabketab.contracts.control import TenantDesiredState, TenantExportCommand, TenantProvisionCommand
from hesabketab.core.infra.tenancy_documents import ControlDocuments, parse_signed
from hesabketab.kernel.security.roots import read_roots
from hesabketab.kernel.security.signing import FileKeyringStore
from hesabketab.platform.api.control_min import ControlFolder

runner = CliRunner()
STAFF = "01890000-0000-7000-8000-000000000001"


class Office:
    def __init__(self, root: Path) -> None:
        self.keys, self.out = root / "keys", root / "control"
        self.folder = ControlFolder(self.out)

    def hk(self, *argv: str, code: int = 0) -> str:
        done = runner.invoke(app, ["control", *argv])
        assert done.exit_code == code, done.output
        return done.output

    def sign(self, *argv: str, code: int = 0, key: str = "dev-control-1") -> str:
        return self.hk(*argv, "--out", str(self.out), "--key", str(self.keys / f"{key}.key"), code=code)

    def order(self, slug: str, *more: str, code: int = 0) -> str:
        who = ("--owner-mobile", "09121234567", "--owner-name", "مالک", "--company-name", "شرکت نمونه")
        return self.sign("provision", "new", slug, *who, *more, code=code)

    def documents(self) -> ControlDocuments:
        return ControlDocuments(
            FileKeyringStore(
                self.keys / "keyring.json", roots=read_roots(self.keys / "roots.json"), allow_development=True
            )
        )


@pytest.fixture
def office(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Office:
    monkeypatch.setenv("HK_CONFIG_FILE", "/nonexistent/hesabketab.toml")
    monkeypatch.setenv("HK_DEPLOYMENT", "moon")  # پیکربندی صفحهٔ داده خوانده نمی‌شود
    made = Office(tmp_path)
    made.hk("keygen", "--dev", "--out", str(made.keys))
    return made


def test_the_first_fiscal_year_is_part_of_the_order(office: Office) -> None:
    path = Path(office.order("school", "--first-year", "2026-09-23:2027-09-22").splitlines()[0])
    year = office.documents().open(parse_signed(path.read_bytes()), TenantProvisionCommand).first_fiscal_year
    assert year is not None
    assert (year.start_date, year.end_date) == (date(2026, 9, 23), date(2027, 9, 22))
    for wrong in ("2026-09-23", "2027-09-22:2026-09-23", "1405-07-01:1406-06-31"):
        office.order("other", "--first-year", wrong, code=EXIT_CONFIG)
    assert office.folder.command("other") is None


def test_the_life_of_a_business_in_documents(office: Office) -> None:
    path = Path(office.order("alborz", "--pack", "clothing").splitlines()[0])
    command = office.documents().open(parse_signed(path.read_bytes()), TenantProvisionCommand)
    assert (command.slug, command.owner_mobile, command.industry_packs) == ("alborz", "09121234567", ("clothing",))
    routing = office.folder.routing()
    assert routing is not None
    assert (routing.version, routing.entries["alborz"].status) == (1, "provisioning")

    limits = ("--entitlement", "core.companies=3", "--entitlement", "core.pos_registers=2:soft")
    office.sign(
        "state", "new", "alborz", *limits, "--entitlement", "ledger.dimensions", "--credit", "credit.sms_parts=5000"
    )
    office.sign("state", "set-status", "alborz", "read_only", "--reason", "unpaid")
    state = office.folder.latest_state("alborz")
    assert state is not None
    assert (state.version, state.status, state.tenant_id) == (2, "read_only", command.tenant_id)
    assert {e.key: (e.limit, e.enforcement) for e in state.entitlements} == {
        "core.companies": (3, "hard"),
        "core.pos_registers": (2, "soft"),
        "ledger.dimensions": (None, "hard"),
    }
    assert state.credit == {"credit.sms_parts": 5000}
    signed = (office.out / "states" / "alborz.00000002.json").read_bytes()
    assert office.documents().open(parse_signed(signed), TenantDesiredState) == state
    routing = office.folder.routing()
    assert routing is not None
    assert (routing.version, routing.entries["alborz"].status) == (3, "read_only")
    office.sign("route", "build")
    routing = office.folder.routing()
    assert routing is not None
    assert routing.version == 4


def test_a_scheduled_state_is_not_brought_forward_by_the_next_order(office: Office) -> None:
    office.order("alborz")
    office.sign("state", "new", "alborz")
    later = ("--effective-at", "2099-01-10T00:00:00+0330")
    said = office.sign("state", "new", "alborz", "--disable", "modules.pos", *later)
    assert "takes effect at 2099-01-10T00:00:00+03:30" in said
    assert "route build" in said
    for order in (("state", "set-status", "alborz", "read_only"), ("state", "new", "alborz", "--credit", "a.b=5")):
        refused = office.sign(*order, code=1)
        assert "version 2 takes effect at 2099-01-09T20:30:00" in refused
        assert "--discard-scheduled" in refused
    assert not (office.out / "states" / "alborz.00000003.json").exists()

    office.sign("state", "set-status", "alborz", "read_only", "--discard-scheduled")
    latest = office.folder.latest_state("alborz")
    assert latest is not None
    assert (latest.version, latest.status, latest.entitlements) == (3, "read_only", ())
    office.sign("state", "new", "alborz", "--credit", "a.b=5")
    latest = office.folder.latest_state("alborz")
    assert latest is not None
    assert (latest.version, latest.status, latest.credit) == (4, "read_only", {"a.b": 5})


def test_a_first_state_in_the_future_can_be_replaced(office: Office) -> None:
    office.order("alborz")
    office.sign("state", "new", "alborz", "--effective-at", "2099-01-10T00:00:00+0330")
    routing = office.folder.routing()
    assert routing is not None
    assert routing.entries["alborz"].status == "provisioning"
    office.sign("state", "new", "alborz", "--discard-scheduled")
    latest, routing = office.folder.latest_state("alborz"), office.folder.routing()
    assert latest is not None
    assert routing is not None
    assert (latest.version, latest.status, routing.entries["alborz"].status) == (2, "active", "active")


@pytest.mark.parametrize(
    ("argv", "says"),
    [
        (("state", "new", "alborz"), "provision new"),
        (("state", "set-status", "alborz", "active"), "alborz"),
    ],
)
def test_an_unknown_business_has_no_state(office: Office, argv: tuple[str, ...], says: str) -> None:
    assert says in office.sign(*argv, code=1)
    assert not (office.out / "states").exists()


def test_bad_values_stop_before_the_key_signs(office: Office) -> None:
    for slug in ("www", "Alborz", "-a", "xn--abc", "a" * 64):
        office.order(slug, code=2)
    assert not (office.out / "commands").exists()
    office.order("alborz")
    assert "already exists" in office.order("alborz", code=1)
    for bad in ("core.companies=-1", "core.companies=many", "=3", "core.companies=3:maybe"):
        office.sign("state", "new", "alborz", "--entitlement", bad, code=2)
    office.sign("state", "new", "alborz", "--credit", "credit.sms_parts=50")
    assert "cannot go down" in office.sign("state", "new", "alborz", "--credit", "credit.sms_parts=49", code=1)
    assert "signs export documents" in office.sign("route", "build", key="dev-export-1", code=2)


@pytest.mark.inv("INV-SEC-02")
def test_keys_are_written_once_and_never_shown(office: Office, tmp_path: Path) -> None:
    said = office.hk("keygen", "--out", str(tmp_path / "real"), "--kid", "control-2027-1")
    path = tmp_path / "real" / "control-2027-1.key"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text())["seed"] not in said
    assert json.loads(said[said.index("{") :])["purpose"] == "control"
    again = office.hk("keygen", "--out", str(tmp_path / "real"), "--kid", "control-2027-1", code=2)
    assert "already exists" in again
    assert "dev-" in office.hk("keygen", "--out", str(tmp_path / "real"), "--kid", "dev-x", code=2)
    assert "purposes" in office.hk("keygen", "--out", str(tmp_path / "real"), "--kid", "x", "--purpose", "y", code=2)
    for file in office.out.rglob("*"):
        assert "seed" not in file.read_text()


def test_an_export_is_ordered_with_a_signed_command(office: Office, tmp_path: Path) -> None:
    order = office.sign("export", "new", "alborz", "backup", "--staff-id", STAFF, code=1)
    assert "no state" in order
    office.order("alborz")
    office.sign("state", "new", "alborz")
    recipient = tmp_path / "recipient.pub"
    recipient.write_text("ab" * 32 + "\n")
    said = office.sign(
        "export", "new", "alborz", "move_to_onprem", "--staff-id", STAFF, "--recipient", str(recipient)
    ).splitlines()
    command = office.documents().open(parse_signed(Path(said[0]).read_bytes()), TenantExportCommand)
    state = office.folder.latest_state("alborz")
    assert state is not None
    assert (command.tenant_id, command.cell_id) == (state.tenant_id, "local")
    assert (command.purpose, command.drain, command.recipient_public_key) == ("move_to_onprem", True, "ab" * 32)
    assert str(command.requested_by_staff_id) == STAFF
    assert "set-status alborz exporting" in said[-1]
    said = office.sign("export", "new", "alborz", "backup", "--staff-id", STAFF).splitlines()
    command = office.documents().open(parse_signed(Path(said[0]).read_bytes()), TenantExportCommand)
    assert (command.drain, command.recipient_public_key) == (False, None)
    assert "exporting" not in said[-1]
    recipient.write_text("not a key")
    wrong = office.sign("export", "new", "alborz", "backup", "--staff-id", STAFF, "--recipient", str(recipient), code=2)
    assert "recipient_public_key" in wrong
    assert "not a key" not in wrong
