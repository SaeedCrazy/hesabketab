"""ناحیهٔ `platform_link.sync`: همگام‌سازی با صفحهٔ کنترل."""

from hesabketab.kernel.modules import SpecFragment

FRAGMENT = SpecFragment(system_tasks=("hesabketab.platform_link.jobs.sync:platform_sync_task",))
