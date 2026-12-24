"""زندگی مرکز اعلان در فرایند HTTP و کارگر."""

from __future__ import annotations

import signal
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from types import FrameType

from fastapi import FastAPI

from hesabketab.kernel.settings import Settings
from hesabketab.kernel.sse.broker import LocalBroker, ValkeyBroker
from hesabketab.kernel.sse.hub import SseHub, configure_sse_hub

__all__ = ["serving_hub", "sse_hub_of", "sse_lifespan"]


def sse_hub_of(settings: Settings) -> SseHub:
    url = settings.valkey_url
    return SseHub(ValkeyBroker(url.resolve()) if url is not None else LocalBroker())


@asynccontextmanager
async def serving_hub(settings: Settings) -> AsyncIterator[SseHub]:
    hub = sse_hub_of(settings)
    previous = configure_sse_hub(hub)
    try:
        async with hub.running():
            yield hub
    finally:
        configure_sse_hub(previous)


@contextmanager
def _closing_on_signal(hub: SseHub) -> Iterator[None]:
    """سرور ASGI پیش از پایان lifespan منتظر بسته شدن همهٔ اتصال‌ها می‌ماند و اتصال SSE خودش تمام نمی‌شود. پس همان
    سیگنال خاموشی، پیش از رسیدن به سرور، جریان‌ها را هم می‌بندد.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = {number: signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGINT)}

    def close(number: int, frame: FrameType | None) -> None:
        hub.close()
        handler = previous[signal.Signals(number)]
        if callable(handler):
            handler(number, frame)

    installed = [
        n for n, handler in previous.items() if callable(handler) and handler is not signal.default_int_handler
    ]
    for number in installed:
        signal.signal(number, close)
    try:
        yield
    finally:
        for number in installed:
            if signal.getsignal(number) is close:
                signal.signal(number, previous[number])


@asynccontextmanager
async def sse_lifespan(app: FastAPI) -> AsyncIterator[None]:
    """lifespan روتر جریان؛ FastAPI آن را پس از lifespan برنامه باز می‌کند، پس پیکربندی آماده است."""
    async with serving_hub(app.state.hk_settings) as hub:
        with _closing_on_signal(hub):
            yield
