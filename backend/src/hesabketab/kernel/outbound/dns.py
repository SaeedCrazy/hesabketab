"""حل نام میزبان در رشته‌های خودش، جدا از رشته‌های `asyncio.to_thread` (۰۱ §۵-۱۲).

`getaddrinfo` لغوپذیر نیست: تماس پس از مهلتش رها می‌شود ولی رشته تا جواب DNS (ده ثانیه و بیشتر) گیر است. نامی که
مستأجر داده می‌تواند عمداً بی‌جواب باشد؛ پس نام‌های مستأجرها و نام‌های خود سامانه رشته‌های جدا دارند و هر مستأجر چند
رشته بیشتر نمی‌گیرد. جا وقتی آزاد می‌شود که رشته واقعاً برگشته باشد، نه وقتی تماس از انتظار دست کشید.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from functools import partial
from uuid import UUID
from weakref import WeakValueDictionary

from hesabketab.kernel.outbound.policy import IpAddress

__all__ = ["Lookups", "NameNotResolvedError", "Resolver", "resolver_for"]

type Resolver = Callable[[str, int], Awaitable[Sequence[IpAddress]]]


class NameNotResolvedError(OSError):
    """نام نشانی ندارد، یا سرور DNS جواب درستی نداد."""


class Lookups:
    def __init__(self, name: str, *, threads: int, per_owner: int) -> None:
        self._threads = ThreadPoolExecutor(threads, thread_name_prefix=name)
        self._per_owner = per_owner
        # کسی که منتظر یا مشغول است semaphore را زنده نگه می‌دارد؛ پس فهرست مستأجرها بزرگ نمی‌شود
        self._slots: WeakValueDictionary[tuple[asyncio.AbstractEventLoop, UUID | None], asyncio.Semaphore]
        self._slots = WeakValueDictionary()

    async def resolve(self, owner: UUID | None, host: str, port: int) -> Sequence[IpAddress]:
        loop = asyncio.get_running_loop()
        slot = self._slots.get((loop, owner))
        if slot is None:
            slot = self._slots[loop, owner] = asyncio.Semaphore(self._per_owner)
        await slot.acquire()

        def free(_: Future[list[IpAddress]]) -> None:
            with contextlib.suppress(RuntimeError):  # حلقه پیش از برگشت رشته بسته شده است
                loop.call_soon_threadsafe(slot.release)

        lookup = self._threads.submit(_lookup, host, port)
        lookup.add_done_callback(free)
        return await asyncio.wrap_future(lookup)


def _lookup(host: str, port: int) -> list[IpAddress]:
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise NameNotResolvedError(f"cannot resolve {host!r}") from exc
    # نشانی link-local با شناسهٔ ناحیه می‌آید؛ شناسه برای سنجش لازم نیست
    return list(dict.fromkeys(ipaddress.ip_address(str(info[4][0]).partition("%")[0]) for info in found))


_SYSTEM = Lookups("dns-system", threads=8, per_owner=8)
_TENANTS = Lookups("dns-tenants", threads=32, per_owner=4)


def resolver_for(tenant_id: UUID | None) -> Resolver:
    """`tenant_id` صاحب نامی است که پرسیده می‌شود؛ `None` یعنی نام در پیکربندی خود سامانه است."""
    return partial((_SYSTEM if tenant_id is None else _TENANTS).resolve, tenant_id)
