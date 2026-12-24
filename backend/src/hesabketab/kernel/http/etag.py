"""هم‌روندی خوش‌بینانه در HTTP (۰۱ §۵-۲۲-۳): `ETag: "<row_version>"` و `If-Match`."""

from __future__ import annotations

import re
from typing import Annotated

from fastapi import Depends, Header

from hesabketab.kernel.http.errors import ErrorCode, ProblemError

__all__ = ["ETAG_RE", "IfMatch", "etag"]

ETAG_RE = re.compile(r'"([1-9][0-9]{0,9})"')
_MAX_VERSION = 2**31 - 1  # row_version یک integer مثبت PostgreSQL است


def etag(row_version: int) -> str:
    return f'"{row_version}"'


async def _expected_version(
    if_match: Annotated[
        str | None,
        Header(
            alias="If-Match",
            description='ETag of the version you read: `"<row_version>"`. Missing: 428, other version: 412.',
            json_schema_extra={"examples": ['"3"']},
        ),
    ] = None,
) -> int:
    """نسخه‌ای که کلاینت خوانده است. مقدار بدشکل، ضعیف (`W/`) یا `*` هیچ نسخه‌ای را نشان نمی‌دهد و کهنه است (۴۱۲)."""
    if if_match is None or not if_match.strip():
        raise ProblemError(ErrorCode.CONCURRENCY_PRECONDITION_REQUIRED)
    match = ETAG_RE.fullmatch(if_match.strip())
    if match is None or int(match[1]) > _MAX_VERSION:
        raise ProblemError(ErrorCode.CONCURRENCY_STALE)
    return int(match[1])


IfMatch = Annotated[int, Depends(_expected_version)]
