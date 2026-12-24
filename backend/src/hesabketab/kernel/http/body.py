"""بدنهٔ درخواست: سقف حجم هر مسیر و بدنهٔ خامی که در هر تلاش دوباره خوانده می‌شود (ADR 0012 §۶)."""

from __future__ import annotations

import asyncio
import hashlib
from tempfile import SpooledTemporaryFile
from typing import Self

from starlette.requests import Request
from starlette.types import Message, Receive

__all__ = ["BULK_LIMIT", "JSON_LIMIT", "SpooledBody"]

MIB = 1024 * 1024
JSON_LIMIT = 2 * MIB
BULK_LIMIT = 5 * MIB
_IN_MEMORY = MIB
_CHUNK = 256 * 1024


class SpooledBody:
    """بدنهٔ مسیر `raw_body`: یک بار و پیش از تراکنش خوانده می‌شود.

    آپلود کند پس هیچ اتصال پایگاه داده‌ای نگه نمی‌دارد، درهم‌ساز آن پیش از گرفتن کلید idempotency معلوم است و تلاش دوباره
    همان بایت‌ها را می‌گیرد. تا یک مگابایت در حافظه می‌ماند و بزرگ‌تر از آن در فایل موقت بی‌نام که با بستن از میان می‌رود.
    """

    def __init__(self) -> None:
        self._file = SpooledTemporaryFile[bytes](max_size=_IN_MEMORY)
        self._hash = hashlib.sha256()
        self.size = 0

    @classmethod
    async def read(cls, request: Request) -> Self:
        body = cls()
        try:
            async for chunk in request.stream():
                body._hash.update(chunk)
                body.size += len(chunk)
                await asyncio.to_thread(body._file.write, chunk)
        except BaseException:
            await body.aclose()
            raise
        return body

    @property
    def digest(self) -> bytes:
        return self._hash.digest()

    async def replay(self, request: Request) -> Request:
        """درخواستی با همان scope که `stream()` و `body()` آن از اول می‌خواند."""
        await asyncio.to_thread(self._file.seek, 0)
        return Request(request.scope, self._receive(request))

    def _receive(self, request: Request) -> Receive:
        left = self.size
        finished = False

        async def receive() -> Message:
            nonlocal left, finished
            if finished:  # پس از پایان بدنه، پیام بعدی قطع شدن کلاینت است
                return await request.receive()
            chunk = await asyncio.to_thread(self._file.read, _CHUNK)
            left -= len(chunk)
            finished = left <= 0
            return {"type": "http.request", "body": chunk, "more_body": not finished}

        return receive

    async def aclose(self) -> None:
        await asyncio.to_thread(self._file.close)
