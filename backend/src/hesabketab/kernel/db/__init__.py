"""اتصال پایگاه داده و migration (۰۱ D-05، D-14، §۵-۵، §۵-۱۴).

- `engine` (فاز ۰): engine همگام و ناهمگام psycopg 3 از `Settings` (PgBouncer و `prepare_threshold` طبق ADR 0001).
- `sqlfiles` (فاز ۰): خواندن و اعمال فایل‌های SQL طراحی (`docs/design/sql`) به ترتیب هارنس.
- `migrate` (فاز ۰): Alembic دو صفحه (صفحهٔ داده با `version_table_schema=core`، صفحهٔ کنترل با `platform`) و
  `core.deployment_info`.
- `meta` (فاز ۰): `MigrationMeta` (برچسب فاز expand/data/contract؛ ۰۱ §۵-۱۴-۱).
- `router`، `uow`، `listeners` (فاز ۱): `TenantRouter`، `UnitOfWork` (یک تراکنش، یک مستأجر) و شنونده‌های
  `after_begin` و `before_cursor_execute`.
"""
