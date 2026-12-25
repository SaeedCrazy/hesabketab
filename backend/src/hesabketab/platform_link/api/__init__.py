"""سطح عمومی ماژول `platform_link`: سرویس‌های کاربردی (services)، سرویس‌های پرس‌وجو (queries)، DTOها و کاتالوگ
خطا.

تنها بخشی از `platform_link` که ماژول‌های دیگر می‌توانند import کنند (۰۱ D-01، §۵-۳).
"""

# GENERATED below by tools/codegen/gen_module_api.py — do not edit; run `hk codegen module-api`.
from hesabketab.platform_link.api.sync import PlatformSync, SyncReport

__all__ = [
    "PlatformSync",
    "SyncReport",
]
