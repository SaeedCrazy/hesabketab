"""انتظار یک خطای کاتالوگ: `with raises_problem(ErrorCode.X) as caught:`؛ کد همیشه سنجیده می‌شود."""

from __future__ import annotations

import pytest

from hesabketab.kernel.http.errors import ErrorCode, ProblemError


def raises_problem(code: ErrorCode) -> pytest.RaisesExc[ProblemError]:
    return pytest.RaisesExc(ProblemError, check=lambda exc: exc.code is code)
