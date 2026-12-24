"""یک سرور Valkey (یا Redis سازگار) تازه برای یک نشست آزمون.

`HK_TEST_VALKEY_URL` سرور آماده را می‌دهد؛ وگرنه `valkey-server` یا `redis-server` همین ماشین با درگاه آزاد بالا می‌آید.
"""

from __future__ import annotations

import os
import shutil
import signal
import socket
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager

import valkey

ENV = "HK_TEST_VALKEY_URL"


def server_binary() -> str | None:
    return shutil.which("valkey-server") or shutil.which("redis-server")


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class ValkeyServer:
    """سروری که آزمون می‌تواند خاموش و روشنش کند."""

    def __init__(self, binary: str) -> None:
        self._binary = binary
        self._port = _free_port()
        self._process: subprocess.Popen[bytes] | None = None
        self.url = f"redis://127.0.0.1:{self._port}/0"

    def start(self) -> None:
        self._process = subprocess.Popen(  # noqa: S603
            [self._binary, "--port", str(self._port), "--bind", "127.0.0.1", "--save", "", "--appendonly", "no"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 10
        with valkey.Valkey.from_url(self.url) as client:
            while True:
                try:
                    client.ping()
                except valkey.ConnectionError:
                    if time.monotonic() > deadline:
                        raise
                    time.sleep(0.02)
                else:
                    return

    def freeze(self) -> None:
        """سرور اتصال را باز نگه می‌دارد ولی دیگر جواب نمی‌دهد؛ مثل شبکه‌ای که بسته‌ها را گم می‌کند."""
        assert self._process is not None
        self._process.send_signal(signal.SIGSTOP)

    def thaw(self) -> None:
        assert self._process is not None
        self._process.send_signal(signal.SIGCONT)

    def stop(self) -> None:
        if self._process is not None:
            self._process.kill()
            self._process.wait()
            self._process = None


@contextmanager
def local_server() -> Iterator[ValkeyServer]:
    binary = server_binary()
    assert binary is not None
    server = ValkeyServer(binary)
    server.start()
    try:
        yield server
    finally:
        server.stop()


@contextmanager
def valkey_url() -> Iterator[str | None]:
    """نشانی سرور، یا None اگر این ماشین هیچ سروری ندارد."""
    if given := os.environ.get(ENV):
        yield given
    elif server_binary() is None:
        yield None
    else:
        with local_server() as server:
            yield server.url
