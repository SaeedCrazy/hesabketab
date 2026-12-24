"""ذخیره‌ساز شیء: `ObjectStore` و پیاده‌سازی دیسک محلی (۰۱ §۶). آداپتر S3 برای SaaS پیش از نخستین سرور آزمایشی می‌آید."""

from hesabketab.kernel.storage.local_fs import LocalFsObjectStore, object_store_for
from hesabketab.kernel.storage.objects import (
    ObjectExistsError,
    ObjectMissingError,
    ObjectStat,
    ObjectStore,
    ObjectStoreError,
    ObjectTooLargeError,
    StoredObject,
    check_key,
    tenant_key,
)

__all__ = [
    "LocalFsObjectStore",
    "ObjectExistsError",
    "ObjectMissingError",
    "ObjectStat",
    "ObjectStore",
    "ObjectStoreError",
    "ObjectTooLargeError",
    "StoredObject",
    "check_key",
    "object_store_for",
    "tenant_key",
]
