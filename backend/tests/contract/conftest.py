"""برنامه‌ای که قراردادش سنجیده می‌شود کامل است: کلید اصلی، دیسک و کلید امضای خروجی خودش را دارد، پس بارگذاری فایل و
درخواست خروجی کامل هم تا آخر می‌رود."""

from pathlib import Path

import pytest
from tests.support.attachments import file_settings

from hesabketab.kernel.security.signers import FileSigner, write_signing_key
from hesabketab.kernel.security.signing import SigningPurpose
from hesabketab.kernel.settings import Settings


@pytest.fixture
def app_settings(app_settings: Settings, tmp_path: Path) -> Settings:
    ready = file_settings(app_settings, tmp_path)
    export = tmp_path / "export.key"
    write_signing_key(export, FileSigner.generate("dev-export-1", SigningPurpose.EXPORT))
    return ready.model_copy(update={"signing": ready.signing.model_copy(update={"export_key_file": export})})
