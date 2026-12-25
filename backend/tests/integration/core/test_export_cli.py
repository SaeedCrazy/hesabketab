"""`hk hkx`: بردن یک کسب‌وکار از یک نصب به نصب دیگر فقط با فرمان، از ساخت کلید تا باز شدن در مقصد."""

from __future__ import annotations

import stat
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest
from tests.support.machine import Machine, new_machine
from tests.support.runtime import rows
from tests.support.signing import rezip
from tests.support.tenants import fake_mobile

pytestmark = [pytest.mark.db, pytest.mark.serial, pytest.mark.inv("INV-EXP-02")]


@pytest.fixture
def machines(make_database: Callable[[str], tuple[str, str]], tmp_path: Path) -> tuple[Machine, Machine]:
    """مبدأ با یک کسب‌وکار و کلید امضای بسته، و مقصد خالی که همان ریشه‌ها را می‌شناسد."""
    source, target = new_machine(make_database, tmp_path / "source"), new_machine(make_database, tmp_path / "target")
    keys, folder = source.office / "keys", source.office / "control"
    signing = ("--out", str(folder), "--key", str(keys / "dev-control-1.key"))
    source.hk("control", "keygen", "--dev", "--out", str(keys), office=True)
    for machine in (source, target):
        (machine.data / "roots.json").write_bytes((keys / "roots.json").read_bytes())
        machine.hk("keys", "init-master")
        machine.hk("migrate")
    order = source.hk(
        "control", "provision", "new", "alborz", *signing, "--owner-mobile", fake_mobile(),
        "--owner-name", "مالک نمونه", "--company-name", "شرکت البرز", office=True,
    ).splitlines()[0]  # fmt: skip
    state = source.hk("control", "state", "new", "alborz", *signing, office=True).splitlines()[0]
    source.hk("tenant", "bootstrap", "--command", order, "--state", state, "--keyring", str(keys / "keyring.json"))
    source.more["HK_SIGNING__EXPORT_KEY_FILE"] = str(keys / "dev-export-1.key")
    target.more["STATE"] = state
    return source, target


def test_a_business_moves_with_commands_only(machines: tuple[Machine, Machine], tmp_path: Path) -> None:
    source, target = machines
    keyring = ("--keyring", str(source.office / "keys" / "keyring.json"))
    target.hk("hkx", "keygen", "--out", str(target.data / "recipient"))
    private, public = (target.data / "recipient" / f"recipient.{kind}" for kind in ("key", "pub"))
    assert stat.S_IMODE(private.stat().st_mode) == 0o600
    assert "never replaced" in target.hk("hkx", "keygen", "--out", str(target.data / "recipient"), ok=False)

    package = tmp_path / "alborz.hkx"
    out = ("--out", str(package))
    said = source.hk("hkx", "export", "--tenant", "alborz", *out, "--recipient", str(public))
    assert "signed by dev-export-1" in said
    assert stat.S_IMODE(package.stat().st_mode) == 0o600
    assert "never replaced" in source.hk("hkx", "export", "--tenant", "alborz", *out, ok=False)
    assert "core.resource.not_found" in source.hk(
        "hkx", "export", "--tenant", "none", "--out", str(tmp_path / "x"), ok=False
    )
    moving = ("--purpose", "move_to_onprem", "--out", str(tmp_path / "y"))
    assert "core.export.wrong_state" in source.hk("hkx", "export", "--tenant", "alborz", *moving, ok=False)
    assert not (tmp_path / "x").exists()
    assert not (tmp_path / "y").exists()

    checked = source.hk("hkx", "verify", str(package))
    assert "secrets: yes" in checked
    assert "no keyring is installed" in target.hk("hkx", "verify", str(package), ok=False)
    assert "alborz (tenant" in target.hk("hkx", "verify", str(package), *keyring)

    tried = target.hk("hkx", "import", str(package), "--check", "--key", str(private), *keyring)
    assert "everything was rolled back" in tried
    assert rows(target.db, "SELECT 1 FROM core.tenant") == []
    done = target.hk("hkx", "import", str(package), "--key", str(private), *keyring)
    assert "apply the signed state" in done
    assert "without secrets" not in done
    assert rows(target.db, "SELECT status FROM core.tenant") == [{"status": "provisioning"}]
    target.hk("tenant", "apply-state", target.more["STATE"])
    assert rows(target.db, "SELECT status FROM core.tenant") == [{"status": "active"}]
    assert "already exists here" in target.hk("hkx", "import", str(package), *keyring, ok=False)
    companies = "SELECT id, code, name FROM core.company"
    assert rows(target.db, companies) == rows(source.db, companies)


def test_what_the_operator_did_wrong_is_said_plainly(machines: tuple[Machine, Machine], tmp_path: Path) -> None:
    source, _ = machines
    package = tmp_path / "a.hkx"
    source.hk("hkx", "export", "--tenant", "alborz", "--out", str(package))
    broken = tmp_path / "broken.hkx"
    with zipfile.ZipFile(package) as archive:
        name = "data/core.company.jsonl.gz"
        changed = archive.read(name)[:-1] + b"x"
    broken.write_bytes(rezip(package.read_bytes(), {name: changed}))
    assert "refused (content_mismatch)" in source.hk("hkx", "verify", str(broken), ok=False)
    broken.write_bytes(b"not a package")
    assert "refused (unsafe_archive)" in source.hk("hkx", "verify", str(broken), ok=False)
    key = tmp_path / "open.key"
    key.write_text("00" * 32)
    key.chmod(0o644)
    assert "set its mode to 0600" in source.hk("hkx", "import", str(package), "--key", str(key), ok=False)
    key.chmod(0o600)
    assert "this package has no secrets" in source.hk("hkx", "import", str(package), "--key", str(key), ok=False)
    source.more.pop("HK_SIGNING__EXPORT_KEY_FILE")
    refused = source.hk("hkx", "export", "--tenant", "alborz", "--out", str(tmp_path / "b.hkx"), ok=False)
    assert "core.export.not_configured" in refused
