"""نصب ابزار CI: sha256 در هر اجرا سنجیده می‌شود (install-tools.sh) و کلید مخزن PGDG با اثر انگشت (install-pgdg.sh)."""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
GOOD = b"#!/bin/sh\necho gitleaks-good\n"
EVIL = b"#!/bin/sh\necho gitleaks-evil\n"


def tool_archive(content: bytes) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        info = tarfile.TarInfo("gitleaks")
        info.size, info.mode = len(content), 0o755
        tar.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


class Vault:
    """مخزن ساختگی: یک ابزار، قفل خودش و خزانهٔ file://."""

    def __init__(self, base: Path) -> None:
        self.repo = base / "repo"
        self.dest = base / "tools"
        self.asset = base / "vault/gitleaks/1.0.0/gitleaks.tar.gz"
        self.asset.parent.mkdir(parents=True)
        (self.repo / "tools/ci").mkdir(parents=True)
        (self.repo / "deploy").mkdir()
        shutil.copy2(REPO / "tools/ci/install-tools.sh", self.repo / "tools/ci/install-tools.sh")
        self.asset.write_bytes(tool_archive(GOOD))
        digest = hashlib.sha256(self.asset.read_bytes()).hexdigest()
        (self.repo / "deploy/versions.lock.toml").write_text(
            f'[tools.gitleaks]\nversion = "1.0.0"\nasset = "gitleaks.tar.gz"\nsha256 = "{digest}"\n', encoding="utf-8"
        )

    def install(self, *args: str) -> tuple[int, str]:
        env = {**os.environ, "HK_CI_TOOLS_DIR": str(self.dest), "HK_TOOL_VAULT_URL": f"file://{self.asset.parents[2]}"}
        proc = subprocess.run(
            [str(self.repo / "tools/ci/install-tools.sh"), *args, "gitleaks"],
            env=env, capture_output=True, text=True, check=False, timeout=60,
        )  # fmt: skip
        return proc.returncode, proc.stdout + proc.stderr

    @property
    def binary(self) -> Path:
        return self.dest / "bin/gitleaks"


@pytest.fixture
def vault(tmp_path: Path) -> Vault:
    return Vault(tmp_path)


def test_install_then_check(vault: Vault) -> None:
    assert vault.install("--check")[0] == 1
    assert vault.install()[0] == 0
    assert vault.binary.read_bytes() == GOOD
    code, out = vault.install("--check")
    assert code == 0
    assert "sha256 ok" in out


def test_tampered_binary_is_reported_and_replaced(vault: Vault) -> None:
    vault.install()
    vault.binary.resolve().write_bytes(EVIL)
    code, out = vault.install("--check")
    assert code == 1
    assert "UNVERIFIED" in out
    assert vault.install()[0] == 0
    assert vault.binary.read_bytes() == GOOD


def test_tampered_link_or_cached_asset_is_replaced(vault: Vault) -> None:
    vault.install()
    vault.binary.unlink()
    vault.binary.write_bytes(EVIL)
    assert vault.install("--check")[0] == 1
    assert vault.install()[0] == 0
    assert vault.binary.read_bytes() == GOOD
    # asset و باینری هر دو با هم عوض شوند هم sha256 قفل نمی‌خواند
    home = vault.dest / "gitleaks-1.0.0"
    (home / "gitleaks.tar.gz").write_bytes(tool_archive(EVIL))
    vault.binary.resolve().write_bytes(EVIL)
    assert vault.install("--check")[0] == 1
    assert vault.install()[0] == 0
    assert vault.binary.read_bytes() == GOOD


def test_binary_installed_without_its_asset_is_not_trusted(vault: Vault) -> None:
    home = vault.dest / "gitleaks-1.0.0"
    home.mkdir(parents=True)
    (vault.dest / "bin").mkdir()
    (home / "gitleaks").write_bytes(EVIL)
    (home / "gitleaks").chmod(0o755)
    vault.binary.symlink_to(home / "gitleaks")
    assert vault.install("--check")[0] == 1
    assert vault.install()[0] == 0
    assert vault.binary.read_bytes() == GOOD


def test_wrong_asset_in_the_vault_is_refused(vault: Vault) -> None:
    vault.asset.write_bytes(tool_archive(EVIL))
    code, out = vault.install()
    assert code == 2
    assert "sha256 mismatch" in out
    assert not vault.binary.exists()


# ---------------------------------------------------------------- کلید امضای مخزن apt
def test_repository_key_must_match_the_pinned_fingerprint(tmp_path: Path) -> None:
    if shutil.which("gpg") is None:
        if os.environ.get("HK_CI_REQUIRE_TOOLS") == "1":
            pytest.fail("gpg is required (apt-get install gnupg)")
        pytest.skip("gpg not installed")
    home = tmp_path / "gpg"
    home.mkdir(mode=0o700)
    env = {**os.environ, "GNUPGHOME": str(home)}

    def new_key(uid: str) -> tuple[bytes, str]:
        gpg = ["gpg", "--batch", "--quiet", "--pinentry-mode", "loopback", "--passphrase", ""]
        subprocess.run([*gpg, "--quick-gen-key", uid, "ed25519", "sign", "never"], env=env, check=True, timeout=60)
        listing = subprocess.run(
            ["gpg", "--batch", "--with-colons", "--list-keys", uid], env=env, check=True, capture_output=True, text=True
        ).stdout
        fingerprint = next(line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr:"))
        armored = subprocess.run(
            ["gpg", "--batch", "--armor", "--export", uid], env=env, check=True, capture_output=True
        )
        return armored.stdout, fingerprint

    good, fingerprint = new_key("repo-key")
    other, _ = new_key("other-key")
    lock = tmp_path / "versions.lock.toml"
    lock.write_text(f'[apt.pgdg]\nkey_fingerprint = "{fingerprint}"\n', encoding="utf-8")

    def verify(content: bytes) -> int:
        key = tmp_path / "key.asc"
        key.write_bytes(content)
        command = [str(REPO / "tools/ci/install-pgdg.sh"), "--verify-key", str(key)]
        checked = subprocess.run(command, env={**env, "HK_VERSIONS_LOCK": str(lock)}, check=False, capture_output=True)
        return checked.returncode

    try:
        assert verify(good) == 0
        assert verify(other) == 1
        assert verify(good + other) == 1  # کلید دوم کنار کلید درست
        assert verify(b"not a key") == 1
    finally:
        subprocess.run(["gpgconf", "--kill", "all"], env=env, check=False)
