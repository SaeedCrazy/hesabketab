"""لایهٔ HTTP مشترک (۰۱ §۵-۵، §۵-۲۲).

فاز ۰: `problem` (RFC 9457)، `errors` (کاتالوگ kernel)، `middleware` (RequestContext)، `health` (زنده و آماده).
فاز ۱: `db_errors` (نگاشت SQLSTATE؛ ۰۱ §۵-۵)، `pagination` (cursor امضاشده)، `filters` (FilterSpec)، `idempotency`
(R-IDEM)، `ratelimit` (GCRA روی Valkey با fallback)، middlewareهای احراز هویت و TenantResolution، و `hk_route`.
"""
