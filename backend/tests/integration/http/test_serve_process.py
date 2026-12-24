"""فرایند واقعی `hk serve`: نشانی کلاینت و خاموش شدن با اتصالی که تمام نمی‌شود."""

from __future__ import annotations

import os
import re
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from tests.support.database import Database

pytestmark = pytest.mark.db

ERRORS = "/api/v1/meta/errors"


@pytest.fixture
def server(db: Database, tmp_path: Path) -> Iterator[tuple[subprocess.Popen[bytes], int]]:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    environment = {k: v for k, v in os.environ.items() if not k.startswith("HK_")} | {
        "HK_DEPLOYMENT": "test",
        "HK_HTTP__TRUSTED_PROXIES": "[]",
        "HK_DB__URL_PRIMARY": "env://HK_T_APP_DSN",
        "HK_DB__URL_DISPATCHER": "env://HK_T_DISPATCHER_DSN",
        "HK_T_APP_DSN": db.dsn("hk_app"),
        "HK_T_DISPATCHER_DSN": db.dsn("hk_dispatcher"),
    }
    arguments = ["serve", "--host", "127.0.0.1", "--port", str(port), "--grace", "1"]
    with (tmp_path / "log").open("wb") as log:
        process = subprocess.Popen(  # noqa: S603 — همین برنامه با آرگومان‌های آزمون
            [sys.executable, "-m", "hesabketab.cli", *arguments],
            cwd=Path(__file__).parents[3],
            env=environment,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    try:
        for _ in range(300):
            if process.poll() is not None:
                break
            with socket.socket() as attempt:
                if attempt.connect_ex(("127.0.0.1", port)) == 0:
                    yield process, port
                    return
            time.sleep(0.1)
        pytest.fail(f"the server did not start:\n{(tmp_path / 'log').read_text()[-4000:]}")
    finally:
        process.kill()
        process.wait()


def test_a_client_cannot_choose_its_own_address(server: tuple[subprocess.Popen[bytes], int]) -> None:
    """بی پراکسی اعلام‌شده، سرآیند `X-Forwarded-For` هیچ سقف تازه‌ای باز نمی‌کند؛ حتی از loopback همین ماشین."""
    _, port = server
    with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
        limits = [
            client.get(ERRORS, headers={"X-Forwarded-For": f"203.0.113.{n}"}).headers["ratelimit"] for n in range(40)
        ]
    left = [int(re.findall(r"\br=(\d+)", limit)[0]) for limit in limits]
    assert left[-1] < left[0] - 10


def test_a_client_that_does_not_read_cannot_block_shutdown(server: tuple[subprocess.Popen[bytes], int]) -> None:
    process, port = server
    request = f"GET {ERRORS} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode()
    with socket.socket() as stalled:
        stalled.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        stalled.connect(("127.0.0.1", port))
        stalled.sendall(request * 100)  # صدها کیلوبایت پاسخ که هیچ‌کس نمی‌خواند
        time.sleep(1)
        process.send_signal(signal.SIGTERM)
        process.wait(timeout=10)
