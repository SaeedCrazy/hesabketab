"""انتظار یک خطای کاتالوگ: `with raises_problem(ErrorCode.X) as caught:`؛ کد همیشه سنجیده می‌شود.

`without_ids`: متن پاسخ برای سنجیدن اینکه رمز یا کدی کوتاه در آن نیامده است.
"""

from __future__ import annotations

import re

import pytest

from hesabketab.kernel.http.errors import ErrorCode, ProblemError


def raises_problem(code: ErrorCode) -> pytest.RaisesExc[ProblemError]:
    return pytest.RaisesExc(ProblemError, check=lambda exc: exc.code is code)


def without_ids(text: str) -> str:
    """متن بی UUIDهایش: سه رقم «123» در شناسهٔ تصادفی یک پاسخ حدود یک بار در هر صد پاسخ اتفاقی پیدا می‌شود."""
    return re.sub(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", "", text)
