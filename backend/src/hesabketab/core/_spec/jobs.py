"""ناحیهٔ `core.jobs`: کار پس‌زمینه، زمان‌بندی و جریان اعلان بی‌درنگ."""

from hesabketab.kernel.jobs.registry import job_kinds
from hesabketab.kernel.jobs.tenants import tenant_directory
from hesabketab.kernel.modules import PermissionSpec, SpecFragment
from hesabketab.kernel.sse.model import SseTopic, register_topic

# تغییر وضعیت کارهای خود کاربر؛ رابط کاربری با آن فهرست و دکمهٔ «آماده شد» را تازه می‌کند
JOBS_TOPIC = register_topic(SseTopic("jobs", "core.job.read"))

FRAGMENT = SpecFragment(
    permissions=(
        PermissionSpec("core.job.read", "perm.core.job.read"),
        PermissionSpec("core.job.read_all", "perm.core.job.read_all"),
        PermissionSpec("core.job.cancel", "perm.core.job.cancel", risk="sensitive", allow_service_account=False),
        PermissionSpec("core.job.manage", "perm.core.job.manage", risk="sensitive", allow_service_account=False),
        PermissionSpec(
            "core.schedule.manage", "perm.core.schedule.manage", risk="sensitive", allow_service_account=False
        ),
    ),
    role_template_grants={
        "admin": (
            "core.job.read",
            "core.job.read_all",
            "core.job.cancel",
            "core.job.manage",
            "core.schedule.manage",
        ),
        "auditor": ("core.job.read", "core.job.read_all"),
        "support_readonly": ("core.job.read",),
    },
    publishes=frozenset({"core.job.dead_lettered"}),
    job_kinds={"core.job.dead_letter_notify": "hesabketab.core.jobs.jobs:DEAD_LETTER_NOTIFY"},
    routers=("hesabketab.core.http.jobs:router", "hesabketab.core.http.jobs:stream_router"),
    provides={
        tenant_directory.name: "hesabketab.core.infra.jobs:TenantReader",
        job_kinds.name: "hesabketab.core.infra.jobs:installed_job_kinds",
    },
)
