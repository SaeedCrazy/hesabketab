"""لایهٔ HTTP مشترک (۰۱ §۵-۵، §۵-۲۲).

`errors` (کاتالوگ و `ProblemError`، بی FastAPI)، `error_catalog` (خواندن و سنجش YAMLها)، `error_codes` (تولیدشده)،
`db_errors` (نگاشت SQLSTATE)، `problem` (RFC 9457)، `middleware` (RequestContext)، `health` (زنده و آماده) و
`authorizer` (درگاه مجوز).

لبه (ADR 0012): `edge` (زنجیرهٔ میان‌افزار)، `route` (`hk_route` و `Uow`)، `idempotency`، `listing` با `cursor` و `page`،
`bulk`، `etag`، `meta` و `openapi`؛ درگاه‌های `credentials` و `tenancy`؛ `settings`، `runtime`، `state` و `headers`.

ماژول‌ها از خود این فایل‌ها import می‌کنند، نه از بسته: `route` به `kernel.db` وابسته است و `kernel.db` به `errors`.
"""
