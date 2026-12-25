"""پوشهٔ سندهای کنترل: تنها حافظهٔ صفحهٔ کنترل حداقلی، و همان پوشه‌ای که سلول می‌خواند (ADR 0018).

```
<folder>/commands/<command_id>.json      # فرمان‌های امضاشده
<folder>/states/<slug>.<version>.json    # همهٔ نسخه‌های حالت مطلوب؛ هیچ نسخه‌ای عوض نمی‌شود
<folder>/routing.json                    # آخرین نمای مسیریابی
```

هیچ کلیدی در آن نیست، پس می‌شود آن را به سلول برد. ساختن نسخهٔ موجود خطاست: دو مدیر که هم‌زمان سند می‌سازند یکی را از دست
نمی‌دهند.
"""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

from hesabketab.contracts.control.v1 import (
    ControlBody,
    RouteEntry,
    RoutingSnapshot,
    SignedDoc,
    TenantDesiredState,
    TenantProvisionCommand,
)
from hesabketab.kernel.security.signing import strict_json
from hesabketab.platform.domain.control_min import ControlDocumentError

__all__ = ["ControlFolder"]

_STATE_RE = re.compile(r"(?P<slug>[a-z0-9][a-z0-9-]*)\.(?P<version>[0-9]{8})\.json")


class ControlFolder:
    def __init__(self, root: Path) -> None:
        self.root = root

    # ---------------------------------------------------------------- خواندن

    def latest_state(self, slug: str) -> TenantDesiredState | None:
        """آخرین نسخهٔ داده‌شده؛ ممکن است هنوز اثر نکرده باشد."""
        versions = self._states().get(slug)
        return self._read(self._state_path(slug, versions[0]), TenantDesiredState) if versions else None

    def state_at(self, slug: str, moment: datetime) -> TenantDesiredState | None:
        """سندی که سلول در این لحظه به کار می‌برد: بالاترین نسخه‌ای که زمان اثرش رسیده است."""
        return self._effective(slug, self._states().get(slug, ()), moment)

    def routing(self) -> RoutingSnapshot | None:
        path = self.root / "routing.json"
        return self._read(path, RoutingSnapshot) if path.exists() else None

    def route_entries(self, moment: datetime) -> dict[str, RouteEntry]:
        """وضعیت هر مستأجر در این لحظه؛ مستأجری که هنوز سند مؤثری ندارد و فقط فرمان ساخت دارد `provisioning` است."""
        entries: dict[str, RouteEntry] = {}
        for path in sorted((self.root / "commands").glob("*.json")):
            if self._signed(path).format == TenantProvisionCommand.FORMAT:
                command = self._read(path, TenantProvisionCommand)
                entries[command.slug] = RouteEntry(
                    tenant_id=command.tenant_id, cell_id=command.cell_id, status="provisioning"
                )
        for slug, versions in self._states().items():
            state = self._effective(slug, versions, moment)
            if state is not None:
                entries[slug] = RouteEntry(
                    tenant_id=state.tenant_id, cell_id=state.placement.cell_id, status=state.status
                )
        return dict(sorted(entries.items()))

    def command(self, slug: str) -> TenantProvisionCommand | None:
        for path in (self.root / "commands").glob("*.json"):
            if self._signed(path).format == TenantProvisionCommand.FORMAT:
                found = self._read(path, TenantProvisionCommand)
                if found.slug == slug:
                    return found
        return None

    # ---------------------------------------------------------------- نوشتن

    def add_state(self, slug: str, document: SignedDoc) -> Path:
        return self._create(self._state_path(slug, document.version), document)

    def add_command(self, command_id: str, document: SignedDoc) -> Path:
        return self._create(self.root / "commands" / f"{command_id}.json", document)

    def replace_routing(self, document: SignedDoc) -> Path:
        path = self.root / "routing.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".routing.")
        with os.fdopen(fd, "wb") as out:
            out.write(document.model_dump_json().encode())
        Path(temporary).chmod(0o644)
        os.replace(temporary, path)
        return path

    # ---------------------------------------------------------------- درونی

    def _state_path(self, slug: str, version: int) -> Path:
        return self.root / "states" / f"{slug}.{version:08d}.json"

    def _states(self) -> Mapping[str, tuple[int, ...]]:
        """نسخه‌های هر مستأجر، تازه‌ترین نخست."""
        found: dict[str, list[int]] = {}
        for path in (self.root / "states").glob("*.json"):
            if match := _STATE_RE.fullmatch(path.name):
                found.setdefault(match["slug"], []).append(int(match["version"]))
        return {slug: tuple(sorted(versions, reverse=True)) for slug, versions in found.items()}

    def _effective(self, slug: str, versions: tuple[int, ...], moment: datetime) -> TenantDesiredState | None:
        for version in versions:
            state = self._read(self._state_path(slug, version), TenantDesiredState)
            if state.effective_at <= moment:
                return state
        return None

    @staticmethod
    def _signed(path: Path) -> SignedDoc:
        return SignedDoc.model_validate(strict_json(path.read_bytes()))

    def _read[T: ControlBody](self, path: Path, model: type[T]) -> T:
        """سندهای خود همین پوشه‌اند، نه سند رسیده از بیرون؛ امضا را سلول می‌سنجد."""
        return model.model_validate(strict_json(self._signed(path).body.encode()))

    @staticmethod
    def _create(path: Path, document: SignedDoc) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("x", encoding="utf-8") as out:
                out.write(document.model_dump_json())
        except FileExistsError:
            raise ControlDocumentError(f"{path.name} already exists; another change was made first") from None
        return path
