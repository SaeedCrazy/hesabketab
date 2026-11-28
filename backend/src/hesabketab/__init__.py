"""حساب‌کتاب — backend: مونولیت ماژولار (۰۱ D-01).

بستهٔ ریشه هیچ زیربسته‌ای را import نمی‌کند؛ ریشهٔ ترکیب (composition root) فقط `app`، `cli` و `registry` است.
"""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("hesabketab")
except PackageNotFoundError:  # اجرای مستقیم از درخت منبع بدون نصب
    __version__ = "0.0.0"

__all__ = ["__version__"]
