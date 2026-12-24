"""کلاینت SSE روی خود برنامهٔ ASGI: `httpx.ASGITransport` پاسخ را تا پایان نگه می‌دارد و جریان بی‌پایان را نشان نمی‌دهد."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlsplit

import httpx
from starlette.types import ASGIApp, Message

WAIT_S = 5.0


class Stream:
    def __init__(self) -> None:
        self.status = 0
        self.headers: dict[str, str] = {}
        self.body = b""  # پاسخ خطا
        self._sent: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._text = ""
        self.started = asyncio.Event()
        self.gone = asyncio.Event()

    async def send(self, message: Message) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
            self.headers = {k.decode().lower(): v.decode() for k, v in message["headers"]}
            self.started.set()
            return
        chunk = message.get("body", b"")
        self.body += chunk
        if chunk:
            self._sent.put_nowait(chunk)
        if not message.get("more_body", False):
            self._sent.put_nowait(None)

    async def next(self, timeout_s: float = WAIT_S) -> dict[str, Any] | None:
        """رویداد بعدی به شکل فیلدهایش؛ heartbeat با کلید `comment` و پایان جریان با `None`."""
        while "\n\n" not in self._text:
            chunk = await asyncio.wait_for(self._sent.get(), timeout_s)
            if chunk is None:
                return None
            self._text += chunk.decode()
        block, self._text = self._text.split("\n\n", 1)
        fields: dict[str, Any] = {}
        for line in block.split("\n"):
            name, _, value = line.partition(":")
            fields[name or "comment"] = value.strip()
        if "data" in fields:
            fields["data"] = json.loads(fields["data"])
        return fields

    async def silent(self, seconds: float = 0.2) -> bool:
        try:
            await self.next(seconds)
        except TimeoutError:
            return True
        return False


@asynccontextmanager
async def open_stream(app: ASGIApp, api: httpx.AsyncClient, url: str, **headers: str) -> AsyncIterator[Stream]:
    """`api` فقط میزبان و گواهی را می‌دهد. خروج از بلوک یعنی کلاینت قطع کرد."""
    stream = Stream()
    target = urlsplit(str(api.base_url.join(url)))
    sent: Mapping[str, str] = {"host": target.netloc, "authorization": api.headers["Authorization"]} | {
        name.replace("_", "-"): value for name, value in headers.items()
    }
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "https",
        "path": target.path,
        "raw_path": target.path.encode(),
        "query_string": target.query.encode(),
        "root_path": "",
        "headers": [(k.encode(), v.encode()) for k, v in sent.items()],
        "client": ("127.0.0.1", 40000),
        "server": (target.hostname, 443),
    }
    first = True

    async def receive() -> Message:
        nonlocal first
        if first:
            first = False
            return {"type": "http.request", "body": b"", "more_body": False}
        await stream.gone.wait()
        return {"type": "http.disconnect"}

    async def serve() -> None:
        await app(scope, receive, stream.send)

    request = asyncio.create_task(serve())
    try:
        await asyncio.wait_for(stream.started.wait(), WAIT_S)
        yield stream
    finally:
        stream.gone.set()
        await asyncio.wait_for(request, WAIT_S)
