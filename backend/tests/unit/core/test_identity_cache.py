"""کش گواهی در حافظهٔ فرایند: سقف ۳۰ ثانیه و پاسخی که در میانهٔ خواندنش چیزی باطل شده است (INV-IAM-16)."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from hesabketab.core.infra.identity_cache import CACHE_TTL_S, CredentialCache
from hesabketab.kernel.context import Principal
from hesabketab.kernel.http.credentials import RequestContextSeed

KEY = b"k" * 32


def seed(user_id: UUID, session_id: UUID | None = None) -> RequestContextSeed:
    return RequestContextSeed(principal=Principal("user", user_id), tenant_id=uuid4(), session_id=session_id)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.mark.inv("INV-IAM-16")
def test_inv_iam_16_another_process_notices_within_30_seconds() -> None:
    """عدد را خود سند داده است؛ این آزمون آن را از ثابت برنامه نمی‌خواند."""
    assert CACHE_TTL_S <= 30
    clock = Clock()
    cache = CredentialCache(clock)
    cache.put(KEY, seed(uuid4()), valid_for_s=3600, generation=cache.generation)
    clock.now += 29
    assert cache.get(KEY) is not None
    clock.now += 1
    assert cache.get(KEY) is None


def test_an_entry_never_outlives_its_credential() -> None:
    clock = Clock()
    cache = CredentialCache(clock)
    cache.put(KEY, seed(uuid4()), valid_for_s=5, generation=cache.generation)
    clock.now += 5
    assert cache.get(KEY) is None
    cache.put(KEY, seed(uuid4()), valid_for_s=0, generation=cache.generation)
    assert cache.get(KEY) is None


@pytest.mark.inv("INV-IAM-16")
def test_inv_iam_16_an_answer_read_before_a_revocation_is_not_kept() -> None:
    """خواننده نسل را برمی‌دارد، نشست را زنده می‌بیند، در این میان خروج COMMIT می‌شود و سپس خواننده پاسخ کهنه را می‌دهد."""
    cache = CredentialCache(Clock())
    user = uuid4()
    generation = cache.generation
    cache.drop(user)
    cache.put(KEY, seed(user), valid_for_s=3600, generation=generation)
    assert cache.get(KEY) is None
    cache.put(KEY, seed(user), valid_for_s=3600, generation=cache.generation)
    assert cache.get(KEY) is not None


def test_dropping_an_owner_leaves_the_others() -> None:
    cache = CredentialCache(Clock())
    mine, session, other = uuid4(), uuid4(), uuid4()
    entries = {b"1": seed(mine), b"2": seed(mine, session), b"3": seed(other)}
    for key, entry in entries.items():
        cache.put(key, entry, valid_for_s=3600, generation=cache.generation)
    cache.drop(session)
    assert [cache.get(key) is not None for key in entries] == [True, False, True]
    cache.drop(mine)
    assert [cache.get(key) is not None for key in entries] == [False, False, True]
