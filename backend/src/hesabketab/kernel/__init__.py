"""چارچوب مشترک حساب‌کتاب (۰۱ §۵-۱، §۵-۲۵).

`kernel` به هیچ ماژول تجاری وابسته نیست (D-01؛ قرارداد layers در backend/.importlinter). زیربسته‌ها و فاز ساختشان:

- `modules`: `ModuleSpec`، `Role`، `Plane` و اعتبارسنجی DAG — فاز ۰.
- `settings`: پیکربندی لایه‌ای pydantic-settings و `SecretRef` (D-18، §۵-۲۰) — فاز ۰.
- `db`: engine، اعمال SQL طراحی و Alembic دو صفحه — فاز ۰؛ `router`، `uow`، `listeners` — فاز ۱.
- `http`: problem+json (RFC 9457)، کاتالوگ خطا، RequestContext، سلامت — فاز ۰؛ pagination، filters، idempotency،
  ratelimit، احراز هویت — فاز ۱.
- `observability`: لاگ JSON با structlog — فاز ۰؛ metrics و tracing — فاز ۱.
- `events`، `jobs`، `security`، `money`، `time`، `storage`، `outbound`، `sse` — فاز ۱؛ `text` — فاز ۲.
"""
