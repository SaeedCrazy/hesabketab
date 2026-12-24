"""نصب واقعی بی راز سرور و کلید اصلی بالا نمی‌آید: بلیت‌های ورود با کلیدی امضا می‌شوند که نباید از نام پایگاه ساخته شود، و
راز رمزساز مالک کسب‌وکار با کلید اصلی مهر می‌شود."""

from __future__ import annotations

from pathlib import Path

import pytest
from structlog.testing import capture_logs

from hesabketab.core.infra.identity_runtime import MissingServerKeyError, require_master_key, require_server_key
from hesabketab.kernel.http.settings import HttpSettings
from hesabketab.kernel.secret_ref import SecretRef
from hesabketab.kernel.security.local_keys import create_master_key
from hesabketab.kernel.settings import Deployment, KmsSettings, Settings


def settings(deployment: Deployment, *, key: bool) -> Settings:
    http = HttpSettings.model_construct(cursor_key=SecretRef.parse("env://HK_KEY") if key else None)
    return Settings.model_construct(deployment=deployment, http=http)


@pytest.mark.parametrize("deployment", ["saas", "onprem", "edge"])
def test_a_real_installation_needs_its_own_server_key(deployment: Deployment) -> None:
    with pytest.raises(MissingServerKeyError, match="HK_HTTP__CURSOR_KEY") as refused:
        require_server_key(settings(deployment, key=False))
    assert deployment in str(refused.value)
    require_server_key(settings(deployment, key=True))


@pytest.mark.parametrize("deployment", ["dev", "test"])
def test_a_developer_machine_starts_without_it(deployment: Deployment) -> None:
    require_server_key(settings(deployment, key=False))


def with_master_key(deployment: Deployment, file: Path) -> Settings:
    return Settings.model_construct(deployment=deployment, kms=KmsSettings(master_key_file=file))


@pytest.mark.parametrize("deployment", ["saas", "onprem", "edge"])
def test_a_real_installation_needs_its_master_key_before_the_first_sign_in(
    deployment: Deployment, tmp_path: Path
) -> None:
    file = tmp_path / "secrets" / "master.key"
    with pytest.raises(MissingServerKeyError, match="hk keys init-master") as refused:
        require_master_key(with_master_key(deployment, file))
    assert str(file) in str(refused.value)
    create_master_key(file)
    require_master_key(with_master_key(deployment, file))
    file.chmod(0o644)
    with pytest.raises(MissingServerKeyError, match="chmod 600"):
        require_master_key(with_master_key(deployment, file))


def test_a_developer_machine_is_told_how_to_make_the_master_key(tmp_path: Path) -> None:
    with capture_logs() as logs:
        require_master_key(with_master_key("dev", tmp_path / "missing.key"))
    assert [(e["event"], "hk keys init-master" in e["fix"]) for e in logs] == [("master_key_unavailable", True)]
