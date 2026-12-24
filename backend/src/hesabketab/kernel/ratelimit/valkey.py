"""شمارندهٔ اتمی در Valkey با Lua: سقف دقیق برای `auth.*` و GCRA برای بقیه.

زمان از خود سرور می‌آید، پس اختلاف ساعت workerها اثری ندارد.
"""

from __future__ import annotations

from typing import Any, cast

import valkey.asyncio as valkey
from valkey.exceptions import ValkeyError

from hesabketab.kernel.ratelimit.model import RateDecision, RateKey, RateLimiterUnavailableError, RatePolicy

__all__ = ["EXACT_LUA", "GCRA_LUA", "ValkeyRateLimiter"]

_TIMEOUT_S = 0.25  # محدودیت نرخ هرگز درخواست را معطل Valkey کند نمی‌کند

# عددهای Lua اعشاری ۵۳ بیتی‌اند؛ میکروثانیهٔ یونیکس (حدود ۲^۵۱) در آن دقیق است. پاسخ با %.0f برمی‌گردد، نه نمایش علمی.
GCRA_LUA = """
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000000 + tonumber(t[2])
local quota, window = tonumber(ARGV[1]), tonumber(ARGV[2]) * 1000000
local interval = math.floor(window / quota)
local burst = interval * quota
local base = math.max(tonumber(redis.call('GET', KEYS[1]) or now), now)
local fresh = base + interval
local wait = fresh - burst - now
local function secs(us) return math.ceil(us / 1000000) end
if wait > 0 then
  return {0, 0, secs(base - now), math.max(1, secs(wait))}
end
redis.call('SET', KEYS[1], string.format('%.0f', fresh), 'PX', math.ceil((fresh - now) / 1000) + 1000)
return {1, math.floor(-wait / interval), secs(fresh - now), 0}
"""


# فهرست زمان درخواست‌های پذیرفته‌شده، کهنه‌ترین در سر (همان `exact.decide_exact`)
EXACT_LUA = """
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000000 + tonumber(t[2])
local quota, window = tonumber(ARGV[1]), tonumber(ARGV[2]) * 1000000
local function secs(us) return math.ceil(us / 1000000) end
local oldest = redis.call('LINDEX', KEYS[1], 0)
while oldest and tonumber(oldest) <= now - window do
  redis.call('LPOP', KEYS[1])
  oldest = redis.call('LINDEX', KEYS[1], 0)
end
local hits = redis.call('LLEN', KEYS[1])
if hits >= quota then
  local newest = redis.call('LINDEX', KEYS[1], -1)
  return {0, 0, secs(newest + window - now), math.max(1, secs(oldest + window - now))}
end
redis.call('RPUSH', KEYS[1], string.format('%.0f', now))
redis.call('PEXPIRE', KEYS[1], window / 1000 + 1000)
return {1, quota - hits - 1, window / 1000000, 0}
"""


class ValkeyRateLimiter:
    def __init__(self, url: str) -> None:
        self._client = valkey.Valkey.from_url(
            url, socket_timeout=_TIMEOUT_S, socket_connect_timeout=_TIMEOUT_S, protocol=3
        )
        self._gcra = self._client.register_script(GCRA_LUA)
        self._exact = self._client.register_script(EXACT_LUA)

    async def hit(self, key: RateKey, policy: RatePolicy) -> RateDecision:
        name = f"rl:{key.tenant_id or '-'}:{key.rate_class}:{key.digest(policy)}"
        script = self._exact if key.rate_class.exact else self._gcra
        try:
            reply = await script(keys=[name], args=[policy.quota, policy.window_s])
        except (ValkeyError, OSError, TimeoutError) as exc:
            raise RateLimiterUnavailableError(type(exc).__name__) from exc
        allowed, remaining, reset, retry = (int(v) for v in cast("list[Any]", reply))
        return RateDecision(allowed=allowed == 1, remaining=remaining, reset_s=reset, retry_after_s=retry)

    async def ping(self) -> bool:
        """آمادگی فرایند (`/system/health/ready`)."""
        try:
            return bool(await self._client.ping())
        except (ValkeyError, OSError, TimeoutError):
            return False

    async def aclose(self) -> None:
        await self._client.aclose()
