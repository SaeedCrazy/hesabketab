"""برنامه‌ای که قراردادش سنجیده می‌شود کامل است: کلید اصلی و دیسک خودش را دارد، پس بارگذاری فایل هم تا آخر می‌رود."""

from pathlib import Path

import pytest
from tests.support.attachments import file_settings

from hesabketab.kernel.settings import Settings


@pytest.fixture
def app_settings(app_settings: Settings, tmp_path: Path) -> Settings:
    return file_settings(app_settings, tmp_path)
