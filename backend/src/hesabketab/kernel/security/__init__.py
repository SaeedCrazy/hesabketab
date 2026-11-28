"""امنیت (۰۱ D-13، D-19، D-21، §۵-۲۱): احراز هویت (`authn`)، بررسی مجوز (`permissions`)، `KeyManager` (`keys`)،
امضا (`signing`) و بستهٔ امضاشدهٔ HK (`hksb`).

ساخت: فاز ۱ نقشهٔ راه؛ `KeyManager` همان‌جا `SecretRef`های `openbao://` و `dpapi://` را resolve می‌کند.
"""
