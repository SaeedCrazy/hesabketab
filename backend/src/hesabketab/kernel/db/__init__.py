"""اتصال پایگاه داده و migration (۰۱ D-05, D-14, §۵-۵، §۵-۱۴).

- `engine`: engineهای psycopg 3 از `Settings` و `DbRouter` (PgBouncer و `prepare_threshold` طبق ADR 0001).
- `uow`: `unit_of_work()`، یک تراکنش برای یک مستأجر؛ تنها جای تنظیم زمینه در پایگاه داده. `guc`: رجیستری و نگهبان GUC.
- `fn`: فراخوانی نوع‌دار توابع SQL. `versioned`: هم‌روندی خوش‌بینانه. `retry`: تکرار 40001 و 40P01.
- `outbox` و `audit`: درج رویداد و ممیزی در پایان تراکنش؛ فقط `uow` صدایشان می‌زند.
- `sqlfiles`، `migrate`، `meta`: فایل‌های SQL طراحی، Alembic دو صفحه و برچسب فاز migration.
"""
