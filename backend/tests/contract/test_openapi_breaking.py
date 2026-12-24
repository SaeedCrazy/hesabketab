"""دروازهٔ تغییر ناسازگار (INV-API-09): هر آزمون یک تغییر واقعی در قرارداد commitشده می‌کارد و oasdiff باید آن را ببیند.

job «openapi» همین فایل را با `HK_CI_REQUIRE_TOOLS=1` اجرا می‌کند؛ آن‌جا نبود oasdiff شکست است.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from hesabketab.cli import app
from hesabketab.cli import openapi as cli
from hesabketab.cli._base import EXIT_CONFIG
from hesabketab.kernel.db.sqlfiles import backend_root

pytestmark = pytest.mark.skipif(
    shutil.which("oasdiff") is None and os.environ.get("HK_CI_REQUIRE_TOOLS") != "1",
    reason="oasdiff not installed (tools/ci/install-tools.sh oasdiff)",
)

ERRORS = "/api/v1/meta/errors"


@pytest.fixture
def released() -> Any:
    """قرارداد صفحهٔ داده به‌اضافهٔ یک مسیر ساختگی که همهٔ شکل‌های لازم آزمون‌ها را دارد."""
    document = json.loads((backend_root() / "openapi" / "data-plane.v1.json").read_text(encoding="utf-8"))
    key = {"name": "Idempotency-Key", "in": "header", "required": False, "schema": {"type": "string"}}
    body = {"type": "object", "properties": {"name": {"type": "string"}, "note": {"type": "string"}}}
    state = {"type": "string", "enum": ["open", "closed"]}
    answer = {
        "type": "object",
        "required": ["state", "phase"],
        "properties": {"state": state, "phase": state | {"x-hk-extensible-enum": True}},
    }
    document["paths"]["/api/v1/core/things"] = {
        "post": {
            "operationId": "core_thing_create",
            "parameters": [key],
            "requestBody": {"content": {"application/json": {"schema": body}}},
            "responses": {"201": {"description": "x", "content": {"application/json": {"schema": answer}}}},
        }
    }
    return document


def _thing(document: Any) -> Any:
    return document["paths"]["/api/v1/core/things"]["post"]


def _answer(document: Any) -> Any:
    return _thing(document)["responses"]["201"]["content"]["application/json"]["schema"]["properties"]


def _input(document: Any) -> Any:
    return _thing(document)["requestBody"]["content"]["application/json"]["schema"]


def _drop_a_path(d: Any) -> None:
    del d["paths"][ERRORS]


def _drop_a_response_field(d: Any) -> None:
    del d["components"]["schemas"]["ErrorEntry"]["properties"]["since"]
    d["components"]["schemas"]["ErrorEntry"]["required"].remove("since")


def _change_a_type(d: Any) -> None:
    d["components"]["schemas"]["ErrorEntry"]["properties"]["status"]["type"] = "string"


def _drop_a_query_parameter(d: Any) -> None:
    d["paths"][ERRORS]["get"]["parameters"] = []


def _drop_an_input_field(d: Any) -> None:
    del _input(d)["properties"]["note"]


def _require_an_input_field(d: Any) -> None:
    _input(d)["required"] = ["name"]


def _shorten_an_input_field(d: Any) -> None:
    _input(d)["properties"]["name"]["maxLength"] = 10


def _require_the_key(d: Any) -> None:
    _thing(d)["parameters"][0]["required"] = True


def _new_value_of_a_closed_enum(d: Any) -> None:
    _answer(d)["state"] = {"type": "string", "enum": ["open", "closed", "void"]}


def _drop_a_value_from_the_input(d: Any) -> None:
    _input(d)["properties"]["note"]["enum"] = ["a"]


BREAKING = [
    _drop_a_path,
    _drop_a_response_field,
    _change_a_type,
    _drop_a_query_parameter,
    _drop_an_input_field,
    _require_an_input_field,
    _shorten_an_input_field,
    _require_the_key,
    _new_value_of_a_closed_enum,
    _drop_a_value_from_the_input,
]


@pytest.mark.inv("INV-API-09")
@pytest.mark.parametrize("change", BREAKING, ids=lambda f: f.__name__.strip("_"))
def test_a_breaking_change_is_refused(released: Any, change: Callable[[Any], None]) -> None:
    revision = copy.deepcopy(released)
    change(revision)
    assert cli.breaking_changes(released, revision)


def _add_a_path(d: Any) -> None:
    d["paths"]["/api/v1/core/others"] = copy.deepcopy(d["paths"]["/api/v1/core/things"])


def _add_an_optional_input(d: Any) -> None:
    _input(d)["properties"]["color"] = {"type": "string"}


def _add_an_output(d: Any) -> None:
    _answer(d)["color"] = {"type": "string"}


def _new_value_of_an_extensible_enum(d: Any) -> None:
    _answer(d)["phase"]["enum"] = ["open", "closed", "void"]


@pytest.mark.inv("INV-API-09")
@pytest.mark.parametrize(
    "change",
    [_add_a_path, _add_an_optional_input, _add_an_output, _new_value_of_an_extensible_enum],
    ids=lambda f: f.__name__.strip("_"),
)
def test_an_addition_is_allowed(released: Any, change: Callable[[Any], None]) -> None:
    revision = copy.deepcopy(released)
    change(revision)
    assert cli.breaking_changes(released, revision) == ""


class Repository:
    """مخزن git ساختگی با همان پوشهٔ قرارداد؛ `hk openapi breaking` روی آن اجرا می‌شود."""

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir()
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str) -> str:
        identity = ["-c", "user.name=ci", "-c", "user.email=ci@localhost", "-c", "commit.gpgsign=false"]
        command = ["git", "-C", str(self.root), *identity, *args]
        return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()  # noqa: S603

    def commit(self, documents: dict[str, Any]) -> None:
        folder = self.root / "backend" / "openapi"
        folder.mkdir(parents=True, exist_ok=True)
        for plane, document in documents.items():
            (folder / f"{plane}-plane.v1.json").write_text(json.dumps(document), encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "contract")


@pytest.fixture
def repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Repository:
    made = Repository(tmp_path / "origin")
    monkeypatch.setattr("hesabketab.cli._source.repo_root", lambda: made.root)
    return made


def breaking(*args: str) -> Result:
    return CliRunner().invoke(app, ["openapi", "breaking", *args])


@pytest.mark.inv("INV-API-09")
def test_the_command_compares_with_the_last_release(repository: Repository, released: Any) -> None:
    repository.commit({})
    first = breaking()
    assert (first.exit_code, "nothing to compare with" in first.output) == (0, True)
    # انتشار پیشین یک مسیر داشت که قرارداد کنونی ندارد
    repository.commit({"data": released})
    repository.git("tag", "v2026.1.0")
    result = breaking()
    assert result.exit_code == 1
    assert "/api/v1/core/things" in result.output
    assert "control: not part of v2026.1.0" in result.output
    # فقط آخرین انتشار مبناست
    current = json.loads((backend_root() / "openapi" / "data-plane.v1.json").read_text(encoding="utf-8"))
    repository.commit({"data": current})
    repository.git("tag", "v2026.2.0")
    result = breaking()
    assert (result.exit_code, "data: compatible" in result.output) == (0, True)
    assert breaking("--base", "v2026.1.0").exit_code == 1


@pytest.mark.inv("INV-API-09")
@pytest.mark.parametrize("ref", ["v2026.9.9", "origin/no-such-branch", "--help"])
def test_an_unknown_ref_closes_the_gate(repository: Repository, ref: str) -> None:
    """غلط املایی در نام مبنا پیش‌تر «not part of» می‌گفت و سبز می‌شد."""
    repository.commit({})
    result = breaking(f"--base={ref}")
    assert (result.exit_code, "not part of" in result.output) == (EXIT_CONFIG, False)


@pytest.mark.inv("INV-API-09")
def test_a_repository_that_cannot_answer_closes_the_gate(
    repository: Repository, released: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository.commit({"data": released})
    repository.git("tag", "v2026.1.0")
    repository.commit({})
    shallow = tmp_path / "shallow"
    command = ["git", "clone", "-q", "--depth", "1", "--no-tags", f"file://{repository.root}", str(shallow)]
    subprocess.run(command, check=True)  # noqa: S603
    for root, reason in ((shallow, "shallow clone"), (tmp_path / "nothing", "git rev-parse")):
        monkeypatch.setattr("hesabketab.cli._source.repo_root", lambda found=root: found)
        result = breaking()
        assert (result.exit_code, reason in result.output) == (EXIT_CONFIG, True), result.output
