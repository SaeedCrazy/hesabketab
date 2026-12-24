"""`hk worker` و `hk scheduler` به شکل فرایند جدا، همراه چند کار آزمون که در لحظهٔ دلخواه می‌ایستند.

فرایند فرزند همان `hesabketab.cli` را اجرا می‌کند؛ فقط `job_kinds` ماژول core سه کار آزمون بیشتر دارد. هماهنگی با آزمون
از راه پرونده است تا با SIGKILL هم کار کند: `<dir>/hold` یعنی بایست، `<dir>/inside` را هر اجرا هنگام ایستادن می‌نویسد.
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from uuid import UUID

from tests.support.database import Database
from tests.support.runtime import Note, leave_effect, spec

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.jobs import JobContext, JobQueue

DIRECTORY = "HK_T_TRIAL_DIR"
FOLLOW_UP = "پس از "


def _trial() -> Path:
    return Path(os.environ[DIRECTORY])


async def _hold(job: JobContext) -> None:
    with (_trial() / "inside").open("a") as marks:
        marks.write(f"{job.job_id} {job.attempt}\n")
    while (_trial() / "hold").exists():  # noqa: ASYNC110 — فرمان از فرایند دیگری می‌آید
        await asyncio.sleep(0.01)


async def _effect_then_hold(uow: UnitOfWork, payload: Note, job: JobContext) -> Any:
    result = await leave_effect(uow, payload, job)
    await JobQueue().enqueue(uow, PLAIN, Note(text=f"{FOLLOW_UP}{job.job_id}"))  # نوشته شد ولی COMMIT نشده است
    await _hold(job)
    return result


class _Call:
    async def prepare(self, uow: UnitOfWork, payload: Note, job: JobContext) -> str:
        return payload.text

    async def call(self, prepared: str, job: JobContext) -> str:
        with (_trial() / "calls").open("a") as calls:
            calls.write(f"{job.job_id}\n")
        await _hold(job)
        return prepared

    async def finish(self, uow: UnitOfWork, payload: Note, prepared: str, result: str, job: JobContext) -> Any:
        return await leave_effect(uow, payload, job)


PLAIN = spec()
STUCK = spec(_effect_then_hold, kind="core.test.stuck")
CALL = spec(_Call(), kind="core.test.call")


# ---------------------------------------------------------------- سمت آزمون


@dataclass
class Trial:
    db: Database
    directory: Path

    def __post_init__(self) -> None:
        self.processes: list[subprocess.Popen[bytes]] = []

    def hold(self) -> None:
        (self.directory / "hold").touch()

    def release(self) -> None:
        (self.directory / "hold").unlink()

    def marks(self, name: str = "inside") -> list[str]:
        path = self.directory / name
        return path.read_text().splitlines() if path.exists() else []

    def inside(self, job_id: UUID, attempt: int) -> bool:
        return f"{job_id} {attempt}" in self.marks()

    def start(self, *arguments: str, **env: str) -> subprocess.Popen[bytes]:
        environment = {k: v for k, v in os.environ.items() if not k.startswith("HK_")} | {
            "HK_DEPLOYMENT": "test",
            "HK_LOG_FORMAT": "json",
            "HK_DB__URL_PRIMARY": "env://HK_T_APP_DSN",
            "HK_DB__URL_DISPATCHER": "env://HK_T_DISPATCHER_DSN",
            "HK_T_APP_DSN": self.db.dsn("hk_app"),
            "HK_T_DISPATCHER_DSN": self.db.dsn("hk_dispatcher"),
            DIRECTORY: str(self.directory),
        }
        with (self.directory / "log").open("ab") as log:
            process = subprocess.Popen(  # noqa: S603 — همین ماژول با آرگومان‌های آزمون
                [sys.executable, "-m", "tests.support.worker_process", *arguments],
                cwd=Path(__file__).parents[2],
                env=environment | env,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        self.processes.append(process)
        return process

    def log(self) -> str:
        return (self.directory / "log").read_text()

    def stop(self) -> None:
        for process in self.processes:
            if process.poll() is None:
                process.kill()
            process.wait()


@contextmanager
def trial(db: Database, directory: Path) -> Iterator[Trial]:
    running = Trial(db, directory)
    try:
        yield running
    finally:
        running.stop()


def terminate(process: subprocess.Popen[bytes], timeout_s: float = 15) -> int:
    process.send_signal(signal.SIGTERM)
    return process.wait(timeout_s)


# ---------------------------------------------------------------- سمت فرزند


def main() -> None:
    from hesabketab import app
    from hesabketab.cli import app as cli
    from hesabketab.kernel.modules import ModuleSpec, Plane, Role

    original = app.modules_for

    def with_trial_jobs(plane: Plane, role: Role) -> tuple[ModuleSpec, ...]:
        jobs = {"PLAIN": PLAIN, "STUCK": STUCK, "CALL": CALL}
        extra = {s.kind: f"tests.support.worker_process:{name}" for name, s in jobs.items()}
        return tuple(
            replace(s, job_kinds={**s.job_kinds, **extra}) if s.name == "core" else s for s in original(plane, role)
        )

    app.modules_for = with_trial_jobs
    cli()


if __name__ == "__main__":
    main()
