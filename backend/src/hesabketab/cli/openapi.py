"""`hk openapi export` و `hk openapi breaking`: قرارداد OpenAPI commitشده و سازگاری آن با انتشار پیش (INV-API-09)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Annotated, Any

import typer

from hesabketab.cli._base import EXIT_CONFIG, err, fail, group
from hesabketab.kernel.modules import Plane, Role

__all__ = ["breaking_changes", "openapi_document", "register"]

RELEASE_TAG = "v[0-9]*"
EXTENSIBLE = "x-hk-extensible-enum"


def openapi_document(plane: Plane) -> str:
    from hesabketab.app import create_app

    role = Role.API if plane is Plane.DATA else Role.PLATFORM_API
    document = create_app(plane, role).openapi()
    return json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def openapi_export(
    plane: Annotated[Plane | None, typer.Option(help="data unless given; --check without it covers both")] = None,
    output: Annotated[Path | None, typer.Option(help="write to this file instead of stdout")] = None,
    check: Annotated[bool, typer.Option("--check", help="fail if the committed document differs")] = False,
    committed: Annotated[Path | None, typer.Argument(help="the file --check compares with")] = None,
) -> None:
    """Export the OpenAPI 3.1 document of one plane, or compare the committed ones (CI job openapi)."""
    if check:
        if committed is not None and plane is None:
            plane = Plane.DATA
        stale = [
            target
            for each in ([plane] if plane is not None else list(Plane))
            if not _is_current(target := committed or _committed(each), openapi_document(each))
        ]
        if stale:
            fail("\n".join(f"{path} is stale: run `hk codegen all`" for path in stale))
        return
    if committed is not None:
        raise typer.BadParameter("a file is only compared with --check")
    document = openapi_document(plane or Plane.DATA)
    if output is not None:
        output.write_text(document, encoding="utf-8")
    else:
        sys.stdout.write(document)


def _committed(plane: Plane) -> Path:
    from hesabketab.kernel.db.sqlfiles import backend_root

    return backend_root() / "openapi" / f"{plane}-plane.v1.json"


def _is_current(path: Path, document: str) -> bool:
    return path.is_file() and path.read_text(encoding="utf-8") == document


def openapi_breaking(
    base: Annotated[str | None, typer.Option(help="git ref to compare with; default: the last release tag")] = None,
) -> None:
    """Refuse a change of the committed contracts that breaks a client of the last release (oasdiff)."""
    ref = base or _last_release()
    if ref is None:
        # نخستین انتشار هنوز نیامده و مشتری‌ای نیست که بشکند
        typer.echo(f"no release tag ({RELEASE_TAG}) yet: nothing to compare with")
        return
    commit = _git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").strip()
    broken = False
    for plane in Plane:
        path = _committed(plane)
        name = f"backend/openapi/{path.name}"
        if not _git("ls-tree", "--name-only", "--full-tree", commit, "--", name).strip():
            typer.echo(f"{plane}: not part of {ref}")
            continue
        released = _git("show", f"{commit}:{name}")
        report = breaking_changes(json.loads(released), json.loads(path.read_text(encoding="utf-8")))
        broken = broken or bool(report)
        err(f"{plane}: breaking changes since {ref}:\n{report}") if report else typer.echo(f"{plane}: compatible")
    if broken:
        fail("inside /api/v1 only additions are allowed (01 §5-22-1)")


def breaking_changes(base: Any, revision: Any) -> str:
    """گزارش oasdiff، یا رشتهٔ خالی. هشدارهایش هم شکست‌اند: DTO و query ما فیلد ناشناخته را رد می‌کنند، پس حذف یا تنگ‌تر
    کردن هر ورودی و حذف یا بازتر کردن هر خروجی مشتری را می‌شکند."""
    tool = shutil.which("oasdiff")
    if tool is None:
        fail("oasdiff not found (tools/ci/install-tools.sh oasdiff)", EXIT_CONFIG)
    _hide_new_values(base, revision)
    with tempfile.TemporaryDirectory(prefix="hk-openapi-") as folder:
        files = [Path(folder, name) for name in ("base.json", "revision.json")]
        for file, document in zip(files, (base, revision), strict=True):
            file.write_text(json.dumps(document), encoding="utf-8")
        result = subprocess.run(  # noqa: S603 — ابزار قفل‌شده و دو فایل موقت خودمان
            [tool, "breaking", *map(str, files), "--fail-on", "WARN", "--format", "text", "--color", "never"],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
    if result.returncode > 1:
        fail(f"oasdiff: {result.stderr.strip()}", EXIT_CONFIG)
    return result.stdout.strip() if result.returncode else ""


def _hide_new_values(base: Any, revision: Any) -> None:
    """مقدار تازهٔ enumای که در هر دو نسخه `x-hk-extensible-enum: true` دارد تغییر ناسازگار نیست (۰۱ §۵-۲۲-۱)."""
    if isinstance(base, dict) and isinstance(revision, dict):
        if base.get(EXTENSIBLE) is True and revision.get(EXTENSIBLE) is True and "enum" in base and "enum" in revision:
            revision["enum"] = [value for value in revision["enum"] if value in base["enum"]]
        for key in base.keys() & revision.keys():
            _hide_new_values(base[key], revision[key])
    elif isinstance(base, list) and isinstance(revision, list):
        for old, new in zip(base, revision, strict=False):
            _hide_new_values(old, new)


def _last_release() -> str | None:
    """آخرین برچسب انتشار در تاریخچهٔ همین شاخه. None فقط وقتی است که مخزن کامل هیچ برچسب انتشاری ندارد."""
    if _git("rev-parse", "--is-shallow-repository").strip() != "false":
        fail("a shallow clone may miss the release tags: fetch the full history (fetch-depth: 0)", EXIT_CONFIG)
    if not _git("tag", "--list", RELEASE_TAG).strip():
        return None
    return _git("describe", "--tags", "--abbrev=0", "--match", RELEASE_TAG).strip()


def _git(*args: str) -> str:
    """خروجی git. شکست آن شکست دروازه است: «چیزی برای سنجش نبود» نباید با «git پاسخ نداد» یکی شود."""
    from hesabketab.cli._source import repo_root

    result = subprocess.run(  # noqa: S603
        ["git", "-C", str(repo_root()), *args],  # noqa: S607 — git ماشین توسعه یا runner
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    if result.returncode != 0:
        fail(f"git {args[0]}: {result.stderr.strip()}", EXIT_CONFIG)
    return result.stdout


def register(app: typer.Typer) -> None:
    openapi = group(app, "openapi")
    openapi.command("export")(openapi_export)
    openapi.command("breaking")(openapi_breaking)
