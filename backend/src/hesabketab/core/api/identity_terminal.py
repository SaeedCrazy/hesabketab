"""پایانهٔ فروش هر دستگاه. جدول پایانه از آنِ ماژول pos است و core آن را نمی‌خواند؛ pos همین درگاه را پیاده می‌کند
(`ModuleSpec.provides={device_terminals.name: "..."}`)."""

from __future__ import annotations

from typing import Protocol
from uuid import UUID

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ProblemError
from hesabketab.kernel.ports import Port, declare_port

__all__ = ["DeviceTerminals", "device_terminals", "terminal_of"]


class DeviceTerminals(Protocol):
    async def terminal_of(self, uow: UnitOfWork, device_id: UUID) -> UUID | None:
        """پایانهٔ فعالی که به این دستگاه بسته است. None: دستگاه پایانه ندارد."""
        ...


device_terminals: Port[DeviceTerminals] = declare_port("device_terminals")


async def terminal_of(uow: UnitOfWork, device_id: UUID) -> UUID | None:
    """نصبی که ماژول pos ندارد پایانه هم ندارد: مجوزی که به یک پایانه محدود است آن‌جا چیزی را باز نمی‌کند."""
    try:
        terminals = device_terminals.get()
    except ProblemError:  # درگاه بسته نشده است
        return None
    return await terminals.terminal_of(uow, device_id)
