"""کوکی‌های نشست مرورگر (INV-SEC-05): `__Host-`، فقط HTTPS، محدود به همین میزبان؛ توکن هرگز به اسکریپت صفحه نمی‌رسد."""

from __future__ import annotations

import secrets

from fastapi import Response

from hesabketab.core.api.identity_auth_dto import SessionIssued
from hesabketab.kernel.http.headers import CSRF_COOKIE, SESSION_COOKIE
from hesabketab.kernel.time.clock import SystemClock

__all__ = ["clear_session", "deliver"]

_BROWSER = frozenset({"web", "pwa"})


def deliver(session: SessionIssued, response: Response) -> SessionIssued:
    """توکن اپ بومی در بدنه می‌رود و توکن مرورگر در کوکی.

    معیار، نوعی است که نشست با آن ساخته شده، نه سرآیند همین درخواست؛ وگرنه اسکریپتی که در صفحه تزریق شده است با
    `X-HK-Client` اپ بومی توکن چرخیده را در بدنه می‌گرفت.
    """
    if session.client_kind not in _BROWSER:
        return session
    max_age = max(0, int((session.expires_at - SystemClock().now()).total_seconds()))
    _set(response, SESSION_COOKIE, session.access_token or "", max_age=max_age, httponly=True)
    # double-submit: صفحه همین را می‌خواند و در `X-HK-CSRF` می‌گذارد
    _set(response, CSRF_COOKIE, secrets.token_urlsafe(24), max_age=max_age, httponly=False)
    return session.model_copy(update={"access_token": None})


def clear_session(response: Response) -> None:
    for name, httponly in ((SESSION_COOKIE, True), (CSRF_COOKIE, False)):
        _set(response, name, "", max_age=0, httponly=httponly)


def _set(response: Response, name: str, value: str, *, max_age: int, httponly: bool) -> None:
    response.set_cookie(name, value, max_age=max_age, path="/", secure=True, httponly=httponly, samesite="lax")
