"""سندهای رسیده از صفحهٔ کنترل در یک پوشه (چیدمان `platform.infra.control_folder`؛ ADR 0018).

پوشه مورد اعتماد نیست: نام پرونده فقط ترتیب و تکرار را معلوم می‌کند و هر محتوا با امضای خودش سنجیده می‌شود. فرستندهٔ شبکه‌ای
فاز ۸ همین `ControlSource` را پیاده می‌کند.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol, override

__all__ = ["ControlItem", "ControlSource", "FolderControlSource"]

_STATE_RE: Final = re.compile(r"(?P<slug>[a-z0-9][a-z0-9-]*)\.(?P<version>[0-9]{8})\.json")
_MAX_DOCUMENT: Final = 1024 * 1024
_MAX_ROUTING: Final = 64 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class ControlItem:
    """`token` با هر تغییر سند عوض می‌شود؛ سندی که یک بار به نتیجه رسیده دوباره خوانده نمی‌شود."""

    name: str
    token: str


class ControlSource(Protocol):
    def keyring(self) -> ControlItem | None: ...

    def routing(self) -> ControlItem | None: ...

    def commands(self) -> Iterable[ControlItem]: ...

    def states(self) -> Iterable[Iterator[ControlItem]]:
        """سندهای هر مستأجر، تازه‌ترین نخست. خواننده تا نخستین سندی پیش می‌رود که پذیرفته شود: سند کامل است و کهنه‌ترها
        چیزی نمی‌افزایند، ولی تازه‌ترین ممکن است هنوز اثر نکرده یا اصلاً سند درستی نباشد."""
        ...

    def read(self, item: ControlItem) -> bytes: ...


class FolderControlSource(ControlSource):
    def __init__(self, root: Path) -> None:
        self._root = root

    @override
    def keyring(self) -> ControlItem | None:
        return self._item(self._root / "keyring.json")

    @override
    def routing(self) -> ControlItem | None:
        return self._item(self._root / "routing.json")

    @override
    def commands(self) -> Iterable[ControlItem]:
        return list(self._listed(sorted((self._root / "commands").glob("*.json"))))

    @override
    def states(self) -> Iterable[Iterator[ControlItem]]:
        found: dict[str, list[tuple[int, Path]]] = {}
        for path in (self._root / "states").glob("*.json"):
            if match := _STATE_RE.fullmatch(path.name):
                found.setdefault(match["slug"], []).append((int(match["version"]), path))
        return [self._listed(path for _, path in sorted(found[slug], reverse=True)) for slug in sorted(found)]

    @override
    def read(self, item: ControlItem) -> bytes:
        limit = _MAX_ROUTING if item.name == "routing.json" else _MAX_DOCUMENT
        with (self._root / item.name).open("rb") as file:
            return file.read(limit + 1)  # یک بایت بیشتر: سند بلندتر از سقف JSON ناقص است و رد می‌شود

    def _listed(self, paths: Iterable[Path]) -> Iterator[ControlItem]:
        return (item for path in paths if (item := self._item(path)) is not None)

    def _item(self, path: Path) -> ControlItem | None:
        try:
            info = path.stat()
        except FileNotFoundError:
            return None
        return ControlItem(path.relative_to(self._root).as_posix(), f"{info.st_size}:{info.st_mtime_ns}:{info.st_ino}")
