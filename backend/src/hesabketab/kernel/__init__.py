"""چارچوب مشترک حساب‌کتاب (۰۱ §۵-۱، §۵-۲۵).

`kernel` به هیچ ماژول تجاری وابسته نیست (D-01؛ قرارداد layers در backend/.importlinter) و فقط با جدول‌های سازوکار `core`
(outbox، audit، idempotency، job، …) SQL خام دارد (tests/unit/arch/test_kernel_sql.py). زیربسته‌ها:

- `modules`: `ModuleSpec` نسخهٔ ۲، `Role`، `Plane` و اعتبارسنجی DAG. `ports`: درگاه‌هایی که ماژول‌ها پیاده می‌کنند.
- `context`: `RequestContext` و نوع‌های تراکنش. `db`: engine، `UnitOfWork`، توابع SQL و Alembic دو صفحه.
- `http`: problem+json (RFC 9457)، کاتالوگ خطا، نگاشت خطای پایگاه داده، سلامت و درگاه مجوز.
- `money`، `text`، `time`، `canonical`، `ids`: نوع‌های پایه، هم‌رفتار با SQL و TypeScript (بردارهای `testdata/`).
- `settings`: پیکربندی لایه‌ای و `SecretRef` (D-18، §۵-۲۰). `observability`: لاگ JSON با پوشاندن راز و دادهٔ شخصی.
- `events`، `jobs`، `security`، `storage`، `outbound`، `sse`: زیرساخت کار پس‌زمینه و رمزنگاری (برش S03).
"""
