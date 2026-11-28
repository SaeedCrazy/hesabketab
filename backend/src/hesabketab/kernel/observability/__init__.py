"""مشاهده‌پذیری (۰۱ D-15، §۵-۱۷).

فاز ۰: `logging` (structlog به JSON در stdout با پوشاندن کلیدهای حساس). فاز ۱: `metrics` (prometheus-client روی پورت
داخلی 9464؛ برچسب tenant_id ممنوع)، `tracing` (OpenTelemetry) و `RedactingProcessor` کامل الگوهای کارت، شبا و کد ملی
(INV-SEC-02).
"""
