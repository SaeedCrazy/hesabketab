"""یک نصب تازه که فقط با فرمان‌های `hk` در فرایند جدا کار می‌کند؛ همان راهی که اپراتور دارد."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from tests.support.database import Database

__all__ = ["Machine", "new_machine"]


@dataclass
class Machine:
    """یک ماشین تازه: پایگاه دادهٔ خالی و پوشهٔ داده‌اش. کلید امضا در پوشهٔ دیگری است که سلول آن را نمی‌شناسد."""

    db: Database
    admin_dsn: str
    data: Path
    office: Path
    more: dict[str, str] = field(default_factory=dict)  # پیکربندی همین آزمون

    def environment(self, **more: str) -> dict[str, str]:
        kept = {k: v for k, v in os.environ.items() if not k.startswith("HK_")}
        return kept | {
            "HK_DEPLOYMENT": "dev",  # فقط این‌جا پیامک‌ها در پروندهٔ dev_sms.log نوشته می‌شوند
            "HK_PUBLIC__APP_DOMAIN": "localhost",
            "HK_HTTP__TRUSTED_PROXIES": "[]",
            "HK_OBJECT_STORE__FS_ROOT": str(self.data / "objects"),
            "HK_KMS__MASTER_KEY_FILE": str(self.data / "master.key"),
            "HK_SIGNING__KEYRING_FILE": str(self.data / "keyring.json"),
            "HK_SIGNING__DEVELOPMENT_ROOTS_FILE": str(self.data / "roots.json"),
            "HK_CONTROL__ROUTING_FILE": str(self.data / "routing.json"),
            "HK_DB__URL_PRIMARY": "env://HK_T_APP_DSN",
            "HK_DB__URL_DISPATCHER": "env://HK_T_DISPATCHER_DSN",
            "HK_DB__URL_DIRECT": "env://HK_T_ADMIN_DSN",
            "HK_T_APP_DSN": self.db.dsn("hk_app"),
            "HK_T_DISPATCHER_DSN": self.db.dsn("hk_dispatcher"),
            "HK_T_ADMIN_DSN": self.admin_dsn,
            **self.more,
            **more,
        }

    def hk(self, *argv: str, ok: bool = True, office: bool = False) -> str:
        """`office=True`: ماشین صفحهٔ کنترل، که هیچ پیکربندی و نشانی پایگاه داده‌ای ندارد."""
        environment = {"PATH": os.environ["PATH"], "PYTHONPATH": os.environ.get("PYTHONPATH", "")}
        done = subprocess.run(  # noqa: S603 — همین برنامه با آرگومان‌های آزمون
            [sys.executable, "-m", "hesabketab.cli", *argv],
            env=environment if office else self.environment(),
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        assert (done.returncode == 0) is ok, f"hk {' '.join(argv)}\n{done.stdout}\n{done.stderr}"
        return done.stdout + done.stderr


def new_machine(make_database: Callable[[str], tuple[str, str]], folder: Path) -> Machine:
    name, dsn = make_database("boot")
    for part in ("data", "office"):
        (folder / part).mkdir(parents=True)
    return Machine(Database(name), dsn, folder / "data", folder / "office")
