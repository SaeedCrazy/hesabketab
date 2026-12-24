"""پشتوانهٔ `auth.*` وقتی Valkey نیست: `core.rate_limit_counter` با یک ردیف برای هر درخواست پذیرفته‌شده.

`window_start` زمان همان درخواست است؛ پس هیچ پنجره‌ای بیش از سقف ندارد و `Retry-After` دقیق است (`exact.decide_exact`).
ساعت پایگاه داده مرجع است و قفل مشورتی کلید درخواست‌های هم‌زمان را پشت هم می‌گذارد، پس سقف با چند فرایند هم دقیق است. ردیف
کهنهٔ هر کلید با درخواست بعدی همان کلید پاک می‌شود و کلید رهاشده را `core.purge_ephemeral` پس از یک روز پاک می‌کند.
این تراکنش زمینهٔ مستأجر ندارد: کلیدها hash شده‌اند و جدول دادهٔ مستأجر نگه نمی‌دارد.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import psycopg
from sqlalchemy import Row, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncEngine

from hesabketab.kernel.ratelimit.model import RateDecision, RateKey, RateLimiterUnavailableError, RatePolicy

__all__ = ["PostgresRateLimiter"]

# دستور جدا، چون شمارش باید snapshotی پس از گرفتن قفل داشته باشد
_LOCK = text("SELECT pg_advisory_xact_lock(hashtextextended('hk.rate:' || :key, 0))")
_HIT = text(
    """
    WITH clock AS MATERIALIZED (
      SELECT c.t, c.t - make_interval(secs => :window) AS since FROM (SELECT clock_timestamp() AS t) c
    ), live AS MATERIALIZED (
      SELECT COALESCE(sum(r.hits), 0)::integer AS hits, min(r.window_start) AS oldest, max(r.window_start) AS newest
        FROM core.rate_limit_counter r, clock
       WHERE r.bucket_key = :key AND r.window_start > clock.since
    ), gone AS (
      DELETE FROM core.rate_limit_counter r USING clock WHERE r.bucket_key = :key AND r.window_start <= clock.since
    ), counted AS (
      INSERT INTO core.rate_limit_counter AS r (bucket_key, window_start, hits)
      SELECT :key, clock.t, 1 FROM clock, live WHERE live.hits < :quota
      ON CONFLICT (bucket_key, window_start) DO UPDATE SET hits = r.hits + 1
      RETURNING 1
    )
    SELECT EXISTS (SELECT FROM counted) AS allowed, live.hits,
           ceil(extract(epoch FROM live.oldest - clock.since))::integer AS until_one,
           ceil(extract(epoch FROM live.newest - clock.since))::integer AS until_all
      FROM live, clock
    """
)


class PostgresRateLimiter:
    def __init__(self, engine: Callable[[], AsyncEngine]) -> None:
        self._engine = engine

    async def hit(self, key: RateKey, policy: RatePolicy) -> RateDecision:
        bucket = f"{key.rate_class.replace('.', '_')}:{key.digest(policy)}"
        params = {"key": bucket, "window": policy.window_s, "quota": policy.quota}
        try:
            async with self._engine().begin() as conn:
                await conn.execute(_LOCK, {"key": bucket})
                row = (await conn.execute(_HIT, params)).one()
        except (DBAPIError, PoolTimeoutError, psycopg.Error, OSError) as exc:
            raise RateLimiterUnavailableError(type(exc).__name__) from exc
        return _decision(row, policy)


def _decision(row: Row[Any], policy: RatePolicy) -> RateDecision:
    if row.allowed:
        return RateDecision(
            allowed=True, remaining=policy.quota - row.hits - 1, reset_s=policy.window_s, retry_after_s=0
        )
    return RateDecision(allowed=False, remaining=0, reset_s=row.until_all, retry_after_s=max(1, row.until_one))
