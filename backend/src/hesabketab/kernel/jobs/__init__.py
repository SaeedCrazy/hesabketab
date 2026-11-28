"""صف کار، dispatcher و زمان‌بند روی PostgreSQL با `FOR UPDATE SKIP LOCKED` (۰۱ D-07، §۴-۳، §۵-۶).

ساخت: فاز ۱ نقشهٔ راه (`queue`، `dispatcher`، `scheduler`، `cron`). Valkey هرگز صف یا منبع حقیقت نیست.
"""
