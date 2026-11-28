-- حساب‌کتاب — Compose توسعه: پایگاه‌های صفحهٔ داده و صفحهٔ کنترل با دستور R-DB (فقط نخستین initdb)
-- نقش‌ها، افزونه‌ها و اسکیماها را `hk migrate` (baseline: docs/design/sql) می‌سازد، نه این فایل.
CREATE DATABASE hk_dev ENCODING 'UTF8' TEMPLATE template0 LC_COLLATE 'C' LC_CTYPE 'C.UTF-8';
CREATE DATABASE hk_platform_dev ENCODING 'UTF8' TEMPLATE template0 LC_COLLATE 'C' LC_CTYPE 'C.UTF-8';
