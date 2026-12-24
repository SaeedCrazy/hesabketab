"""فرمان‌های `hk worker`، `hk scheduler` و `hk keys`: گزینه‌ها، رد پیکربندی ناقص و چاپ نشدن کلید."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from typer.testing import CliRunner

import hesabketab.cli.scheduler
import hesabketab.cli.worker
from hesabketab.cli import app
from hesabketab.cli._base import EXIT_CONFIG
from hesabketab.cli.worker import WorkerOptions, _run_all, _worker_id
from hesabketab.kernel.jobs import QueueName
from hesabketab.kernel.modules import Role


def hk(*argv: str) -> Any:
    return CliRunner().invoke(app, list(argv))


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Role, WorkerOptions | None, bool]]:
    calls: list[tuple[Role, WorkerOptions | None, bool]] = []

    def start(role: Role, *, worker: WorkerOptions | None, scheduler: bool) -> None:
        calls.append((role, worker, scheduler))

    monkeypatch.setattr(hesabketab.cli.worker, "start", start)
    monkeypatch.setattr(hesabketab.cli.scheduler, "start", start)
    return calls


def test_the_options_of_the_worker(started: list[tuple[Role, WorkerOptions | None, bool]]) -> None:
    assert hk("worker").exit_code == 0
    limits = ["--concurrency", "3", "--heavy-cap", "1", "--grace", "5"]
    assert hk("worker", "--queues", "heavy, report", *limits).exit_code == 0
    assert hk("worker", "--with-scheduler", "--role", "edge").exit_code == 0
    assert hk("scheduler").exit_code == 0
    every = tuple(q.value for q in QueueName)
    assert started == [
        (Role.WORKER, WorkerOptions(every), False),
        (Role.WORKER, WorkerOptions(("heavy", "report"), 3, 1, timedelta(seconds=5)), False),
        (Role.EDGE, WorkerOptions(every), True),
        (Role.SCHEDULER, None, True),
    ]


def test_wrong_options_are_refused(started: list[tuple[Role, WorkerOptions | None, bool]]) -> None:
    wrong = hk("worker", "--queues", "heavy,fast")
    assert wrong.exit_code == EXIT_CONFIG
    assert "unknown queue fast" in wrong.output
    for argv in (["--concurrency", "0"], ["--concurrency", "65"], ["--grace", "601"], ["--role", "api"]):
        assert hk("worker", *argv).exit_code == EXIT_CONFIG, argv
    assert started == []


def test_every_process_has_its_own_name() -> None:
    names = {_worker_id() for _ in range(20)}  # همان میزبان و pid
    assert len(names) == 20
    assert all(len(name) <= 80 for name in names)


async def test_one_broken_part_closes_the_others_and_is_reported() -> None:
    stop, closed = asyncio.Event(), []

    async def steady(name: str) -> None:
        await stop.wait()
        await asyncio.sleep(0)
        closed.append(name)

    async def broken() -> None:
        raise KeyError("bug")

    async with asyncio.timeout(2):
        with pytest.raises(KeyError):
            await _run_all([steady("worker"), broken(), steady("scheduler")], stop.set)
    assert sorted(closed) == ["scheduler", "worker"]


def test_the_key_commands_never_print_a_key(tmp_path: Path) -> None:
    file, tenant = tmp_path / "master.key", str(uuid4())
    assert hk("keys", "verify", "--file", str(file)).exit_code == EXIT_CONFIG
    printed = [hk("keys", "init-master", "--file", str(file))]
    assert printed[0].exit_code == 0
    before = file.read_bytes()
    again = hk("keys", "init-master", "--file", str(file))
    assert (again.exit_code, file.read_bytes()) == (EXIT_CONFIG, before)  # کلید موجود هرگز جایگزین نمی‌شود
    for argv in (["verify"], ["rotate-tenant", tenant], ["rotate-tenant", tenant]):
        printed.append(hk("keys", *argv, "--file", str(file)))
        assert printed[-1].exit_code == 0, printed[-1].output
    refused = hk("keys", "destroy-tenant", tenant, "--confirm", str(uuid4()), "--file", str(file))
    assert refused.exit_code == EXIT_CONFIG
    assert hk("keys", "destroy-tenant", tenant, "--confirm", tenant, "--file", str(file)).exit_code == 0
    late = hk("keys", "rotate-tenant", tenant, "--file", str(file))
    assert late.exit_code != 0  # کلید نابودشده زنده نمی‌شود
    secret = before.decode("ascii", "ignore").strip()
    assert all(secret not in result.output for result in [*printed, again, refused, late])
