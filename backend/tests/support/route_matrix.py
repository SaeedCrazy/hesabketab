"""یک درخواست درست برای هر مسیر برنامه، روی دادهٔ واقعی دو کسب‌وکار (tests/security/test_isolation_api.py).

شناسه‌ها از پایگاه داده می‌آیند: `/core/roles/{id}` نقشی واقعی از همان «جا» (`Site`) است. مسیری که بدنه، پرس‌وجو یا
پارامترش این‌جا نیامده آزمون را می‌شکند، پس مسیر تازه بی‌صدا از ماتریس بیرون نمی‌ماند.
"""

from __future__ import annotations

import itertools
import re
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Any, Final
from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI
from fastapi.dependencies.utils import get_flat_dependant
from tests.support.approvals import subject, submit
from tests.support.attachments import PAPER, PAPERS, PDF
from tests.support.authz import assign, membership_of, new_role
from tests.support.database import Database
from tests.support.ledger import RENT, Books
from tests.support.tenants import Member, SeedTenant, add_member, fake_mobile, just_now

from hesabketab import __version__
from hesabketab.core.api import AuditService
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.openapi import api_routes
from hesabketab.kernel.http.route import RoutePolicy

__all__ = [
    "CATALOGUES",
    "ENDLESS",
    "FILTERS",
    "OF_COMPANY",
    "UNFILTERED",
    "WAGE",
    "Furnisher",
    "Operation",
    "Site",
    "footprint",
    "new_session",
    "nobody",
    "operations",
]

ENDLESS: Final = "core_event_stream"  # پاسخ درستش تمام نمی‌شود؛ فقط در آزمون ردشدن‌ها می‌آید
WAGE: Final = "payroll.leave.hours_per_day"
SCANNED: Final = "core.attachment.scanned"
UNLOCK: Final = "ledger.period.unlock"
_CODES = itertools.cycle(range(30, 100))
type Make = Callable[["Site", str], Any]

# ---------------------------------------------------------------- هر شناسهٔ مسیر مال کدام جدول است

_OF_COMPANY = "company_id = %(company)s"
# واژهٔ پیش از پارامتر در مسیر ← (جدول، شرط). شناسهٔ خود شرکت و شخص از `Site` می‌آید.
TABLES: Final[Mapping[str, tuple[str, str]]] = {
    "api-keys": ("core.api_key", "revoked_at IS NULL"),
    "approval-policies": ("core.approval_policy", _OF_COMPANY),
    "approval-requests": ("core.approval_request", _OF_COMPANY),
    "attachment-links": ("core.attachment_link", "true"),
    "attachments": ("core.attachment", _OF_COMPANY),
    "audit-log": ("core.audit_log", _OF_COMPANY),
    "branches": ("core.branch", _OF_COMPANY),
    "custom-fields": ("core.custom_field_def", "true"),
    "data-subject-requests": ("core.data_subject_request", "true"),
    "devices": ("core.device", _OF_COMPANY),
    "exports": ("core.tenant_export", "true"),
    "jobs": ("core.job", "true"),
    "legal-holds": ("core.legal_hold", "scope = 'company'"),
    "invitations": ("core.membership_invitation", "true"),
    "members": ("core.tenant_membership", "NOT is_owner AND status = 'active'"),
    "number-reservations": ("core.number_reservation", "true"),
    "number-series": ("core.number_series", f"{_OF_COMPANY} AND allocation = 'reserved_ranges'"),
    "role-assignments": ("core.role_assignment", "revoked_at IS NULL"),
    "roles": ("core.role", "NOT is_system AND is_active"),
    "schedules": ("core.job_schedule", "NOT is_system"),
    "sod-rules": ("core.sod_rule", "true"),
    "support-access-grants": ("core.support_access_grant", "true"),
    "deliveries": ("core.webhook_delivery", "true"),
    "endpoints": ("core.webhook_endpoint", "true"),
    "accounts": ("ledger.account", f"{_OF_COMPANY} AND code > '7229' AND code < '73'"),
    "dimension-types": ("ledger.dimension_type", "kind = 'user'"),
    "dimension-values": (
        "ledger.dimension_value",
        f"{_OF_COMPANY} AND slot = 4 AND is_active AND parent_id IS NULL AND NOT is_group",
    ),
    "fiscal-periods": ("ledger.fiscal_period", _OF_COMPANY),
    "fiscal-years": ("ledger.fiscal_year", _OF_COMPANY),
    "journals": ("ledger.journal", _OF_COMPANY),
    "drafts": ("ledger.journal_draft", _OF_COMPANY),
    "posting-rules": ("ledger.posting_rule", f"{_OF_COMPANY} AND posting_key = 'ledger.rounding'"),
    "rate-types": ("ledger.rate_type", "true"),
    "overrides": ("rules.param_override", _OF_COMPANY),
    "snapshots": ("rules.calc_snapshot", _OF_COMPANY),
}
# پیش‌نویس و سند ثبت‌شده یک مسیر دارند؛ این کارها فقط روی پیش‌نویس معنا دارد
DRAFTS: Final = frozenset({"ledger_journal_update", "ledger_journal_submit", "ledger_journal_delete"})
COMPANIES: Final = frozenset({"companies", "copy-from"})
OF_COMPANY: Final = COMPANIES | {kind for kind, (_, where) in TABLES.items() if where.startswith(_OF_COMPANY)}
CATALOGUES: Final = frozenset({"packages"})  # بستهٔ قواعد مال همهٔ کسب‌وکارهاست
# پارامترهایی که شناسهٔ دادهٔ کسب‌وکار نیستند
FIXED: Final[Mapping[str, Mapping[str, str]]] = {
    "core/notification-templates": {"code": "core.approval_needed", "channel": "in_app", "locale": "fa-IR"},
    "core/retention-overrides": {"class_code": "attachment"},
    "core/settings": {"key": "core.numbering.device_window"},
    "me/settings": {"key": "core.locale"},
    "ledger/coa-templates": {"code": "ir.general", "version": "1"},
    "ledger/companies": {"module": "sales"},
    "ledger/fiscal-periods": {"module": "sales"},
    "rules/params": {"key": WAGE},
}


def _setting(s: Site) -> dict[str, Any]:
    return {"level": "company", "company_id": s.company}


def _voucher(s: Site) -> dict[str, Any]:
    line = {"account_id": s["accounts"]}
    lines = [line | {"debit": "5000"}, line | {"credit": "5000"}]
    return {"journal_date": "2026-11-22", "description": s.mark, "lines": lines}


def _rate(s: Site, n: str) -> dict[str, Any]:
    return {"currency": "USD", "rate": "900000", "rate_date": "2026-11-22", "rate_type": s.rate_type}


def _in_a_month() -> str:
    return f"{(just_now() + timedelta(days=30)).date()}T00:00:00Z"


# بدنه‌ای که مالک همان «جا» با آن کار را انجام می‌دهد. `n` در هر درخواست تازه است.
BODIES: Final[Mapping[str, Make]] = {
    "core_auth_pin_login": lambda s, n: {"membership_id": s["members"], "pin": "482915"},
    "core_auth_password_change": lambda s, n: {"new_password": f"long enough {n}"},
    "core_auth_switch_tenant": lambda s, n: {"tenant_id": str(s.tenant.id)},
    "core_auth_totp_enroll": lambda s, n: {},
    "core_auth_totp_confirm": lambda s, n: {"code": "123456"},
    "core_api_key_create": lambda s, n: {
        "name": s.name(n), "permissions": ["core.member.read"], "expires_at": _in_a_month(),
    },
    "core_approval_policy_create": lambda s, n: {
        "subject_type": "ledger.fiscal_period", "company_id": s.company, "name": s.name(n),
        "steps": [{"approver_kind": "permission", "permission": UNLOCK}],
    },
    "core_approval_policy_update": lambda s, n: {"name": s.name(n)},
    "core_approval_request_cancel": lambda s, n: {"reason": "اشتباه بود"},
    "core_approval_request_decide": lambda s, n: {"decision": "approve", "step_no": 1},
    "core_attachment_create": lambda s, n: PDF,
    "core_attachment_link_create": lambda s, n: {"owner_type": PAPER, "owner_id": s.paper},
    "core_audit_export": lambda s, n: {},
    "core_audit_verify": lambda s, n: {},
    "core_branch_create": lambda s, n: {"company_id": s.company, "code": n, "name": s.name(n)},
    "core_branch_update": lambda s, n: {"name": s.name(n)},
    "core_company_create": lambda s, n: {
        "code": n, "name": s.name(n), "first_fiscal_year": {"start_date": "2026-03-21", "end_date": "2027-03-20"},
    },
    "core_company_update": lambda s, n: {"legal_name": s.name(n)},
    "core_custom_field_create": lambda s, n: {
        "entity_type": "parties.party", "code": f"f_{n}", "data_type": "text", "label_fa": s.name(n),
    },
    "core_custom_field_update": lambda s, n: {"label_fa": s.name(n)},
    "core_data_request_create": lambda s, n: {
        "request_type": "access", "subject_type": "user", "subject_id": s.clerk,
    },
    "core_data_request_approve": lambda s, n: {"note": s.name(n)},
    "core_data_request_execute": lambda s, n: {"note": s.name(n)},
    "core_data_request_reject": lambda s, n: {"note": s.name(n)},
    "core_device_create": lambda s, n: {
        "company_id": s.company, "branch_id": s["branches"], "kind": "pos", "name": s.name(n),
    },
    "core_device_revoke": lambda s, n: {"reason": "گم شد"},
    "core_export_request": lambda s, n: {"purpose": "backup"},
    "core_legal_hold_place": lambda s, n: {"scope": "company", "company_id": s.company, "reason": s.name(n)},
    "core_member_invitation_create": lambda s, n: {
        "display_name": s.name(n), "phone": fake_mobile(), "role_ids": [s["roles"]],
    },
    "core_member_invitation_accept": lambda s, n: {"token": n * 4, "display_name": "مهمان"},
    "core_member_update": lambda s, n: {"status": "suspended"},
    "core_member_pin_set": lambda s, n: {"pin": "482915"},
    "core_role_assignment_create": lambda s, n: {"role_id": s["roles"], "scopes": {"company_ids": [s.company]}},
    "core_notification_preference_update": lambda s, n: {
        "data": [{"category": "core.approval", "channel": "sms", "enabled": False}],
    },
    "core_notification_template_update": lambda s, n: {"body": s.name(n)},
    "core_notification_mark_read": lambda s, n: {"ids": [s.notice]},
    "core_number_reservation_close": lambda s, n: {"reason": "دستگاه گم شد"},
    "core_number_series_create": lambda s, n: {
        "company_id": s.company, "branch_id": s["branches"], "scope": "branch", "code": n, "name": s.name(n),
        "doc_type": f"test.{re.sub('[0-9]', 'x', n)}", "pattern": f"{n}-{{jy}}-{{seq:4}}",
        "allocation": "reserved_ranges", "reset_policy": "jalali_year",
    },
    "core_number_series_update": lambda s, n: {"name": s.name(n)},
    "core_number_reservation_create": lambda s, n: {"device_id": s["devices"], "date": "2026-11-22", "size": 10},
    "core_number_void_create": lambda s, n: {"first": 1, "period_key": "jy:1405", "reason": "برگهٔ پاره"},
    "core_retention_update": lambda s, n: {"days": 4000},
    "core_role_create": lambda s, n: {"name": s.name(n), "permissions": ["core.member.read"]},
    "core_role_update": lambda s, n: {"name": s.name(n)},
    "core_role_permissions_set": lambda s, n: {"permissions": ["core.role.read"]},
    "core_schedule_create": lambda s, n: {
        "code": f"user.{n}", "kind": "core.test.report", "cron": "30 7 * * *", "payload": {"text": s.mark},
    },
    "core_schedule_update": lambda s, n: {"cron": "40 8 * * *"},
    "core_service_account_create": lambda s, n: {"display_name": s.name(n), "role_ids": [s["roles"]]},
    "core_setting_update": lambda s, n: _setting(s) | {"value": 500},
    "core_sod_rule_create": lambda s, n: {
        "kind": "static_conflict", "name": s.name(n), "company_id": s.company,
        "permission_a": "ledger.journal.create", "permission_b": "ledger.period.lock",
    },
    "core_sod_rule_update": lambda s, n: {"name": s.name(n)},
    "core_support_access_grant": lambda s, n: {"valid_hours": 2},
    "core_webhook_endpoint_create": lambda s, n: {
        "url": f"https://example.com/{n}", "event_types": [SCANNED], "description": s.mark,
    },
    "core_webhook_endpoint_update": lambda s, n: {"description": s.name(n)},
    "ledger_account_create": lambda s, n: {
        "parent_id": s.group, "code": s.free_code(), "name": s.name(n), "kind": "posting",
    },
    "ledger_account_update": lambda s, n: {"description": s.name(n)},
    "ledger_account_dimension_rules_set": lambda s, n: {"rules": {}},
    "ledger_account_move": lambda s, n: {"new_parent_id": s.group},
    "ledger_coa_apply_extension": lambda s, n: {"code": "ir.retail", "version": 1},
    "ledger_coa_apply_template": lambda s, n: {"code": "ir.general", "version": 1},
    "ledger_coa_copy": lambda s, n: {},
    "ledger_coa_levels_set": lambda s, n: {
        "code_mode": "free", "levels": [{"level_no": k, "name_fa": f"سطح {k}"} for k in (1, 2, 3)],
    },
    "ledger_company_config_update": lambda s, n: {"require_review_before_finalize": True},
    "ledger_fiscal_year_create": lambda s, n: {
        "code": n[:8], "start_date": "2027-03-21", "end_date": "2028-03-19",
    },
    "ledger_posting_rule_create": lambda s, n: {
        "posting_key": "ledger.rounding", "account_id": s["accounts"], "priority": 7, "note": s.mark,
    },
    "ledger_posting_rule_resolve": lambda s, n: {"posting_key": "ledger.rounding"},
    "ledger_posting_rule_update": lambda s, n: {"note": s.name(n)},
    "ledger_dimension_type_create": lambda s, n: {
        "code": f"t_{n}", "name": s.name(n), "slot": 4, "is_hierarchical": True,
    },
    "ledger_dimension_type_update": lambda s, n: {"name": s.name(n)},
    "ledger_dimension_value_create": lambda s, n: {"code": n, "name": s.name(n), "company_id": s.company},
    "ledger_dimension_value_update": lambda s, n: {"name": s.name(n)},
    "ledger_dimension_value_merge": lambda s, n: {"winner_id": s.winner},
    "ledger_exchange_rate_set": _rate,
    "ledger_exchange_rate_import": lambda s, n: {"rates": [_rate(s, n)]},
    "ledger_period_module_lock_set": lambda s, n: {"reason": "شمارش انبار"},
    "ledger_fiscal_period_status_set": lambda s, n: {"to": "soft_closed", "reason": "پایان ماه"},
    "ledger_fiscal_period_unlock_request": lambda s, n: {"reason": "سند جا مانده است"},
    "ledger_fiscal_year_update": lambda s, n: {"books_registration_code": "1405-1"},
    "ledger_journal_create": lambda s, n: _voucher(s) | {"company_id": s.company},
    "ledger_journal_validate": lambda s, n: _voucher(s) | {"company_id": s.company},
    "ledger_journal_import": lambda s, n: {
        "company_id": s.company, "attachment_id": s["attachments"], "amount_unit": "IRR",
    },
    "ledger_journal_update": lambda s, n: _voucher(s),
    "ledger_journal_copy": lambda s, n: {},
    "ledger_journal_reverse": lambda s, n: {"date": "2026-11-23"},
    "ledger_journal_void": lambda s, n: {"reason": "اشتباه در حساب"},
    "ledger_rate_type_create": lambda s, n: {"code": f"r_{n}", "name": s.name(n)},
    "ledger_rate_type_update": lambda s, n: {"name": s.name(n)},
    "core_me_update": lambda s, n: {"display_name": s.name(n)},
    "core_my_setting_update": lambda s, n: {"value": "en-US"},
    "rules_override_create": lambda s, n: {
        "company_id": s.company, "key": WAGE, "effective_from": "2026-03-21", "value": {"v": "8"},
        "basis_kind": "company_policy", "basis_ref": s.mark,
    },
    "rules_override_revoke": lambda s, n: {"reason": "دیگر لازم نیست"},
}  # fmt: skip

QUERIES: Final[Mapping[str, Make]] = {
    "core_attachment_create": lambda s, n: {"company_id": s.company},
    "core_custom_field_schema": lambda s, n: {"entity_type": "parties.party"},
    "core_number_series_gaps": lambda s, n: {"period": "jy:1405"},
    "core_number_series_preview": lambda s, n: {"date": "2026-11-22"},
    "core_setting_delete": lambda s, n: _setting(s),
    "core_setup_task_list": lambda s, n: {"company_id": s.company},
    "ledger_fiscal_year_for_date": lambda s, n: {"company_id": s.company, "date": "2026-11-22"},
    "ledger_journal_list": lambda s, n: {"company_id": s.company},
    "ledger_period_module_lock_delete": lambda s, n: {"reason": "شمارش تمام شد"},
    "rules_value_get": lambda s, n: {"key": WAGE, "on": "2026-11-22", "company_id": s.company},
    ENDLESS: lambda s, n: {"topics": "jobs"},
}
# نام پارامتر پرس‌وجو ← شناسهٔ همان «جا»؛ برای پرسیدن از هر فهرست دربارهٔ دادهٔ دیگری
FILTERS: Final[Mapping[str, Callable[[Site], str]]] = {
    "company_id": lambda s: s.company,
    "branch_id": lambda s: s["branches"],
    "device_id": lambda s: s["devices"],
    "endpoint_id": lambda s: s["endpoints"],
    "parent_id": lambda s: s.group,
    "account_id": lambda s: s["accounts"],
    "dimension_value_id": lambda s: s["dimension-values"],
    "rate_type_id": lambda s: s["rate-types"],
    "grant_id": lambda s: s["support-access-grants"],
    "schedule_id": lambda s: s["schedules"],
    "subject_id": lambda s: s.clerk,
    "user_id": lambda s: s.clerk,
    "actor_user_id": lambda s: s.owner,
    "created_by": lambda s: s.owner,
    "requested_by": lambda s: s.owner,
    "resource_id": lambda s: s["roles"],
    "staff_id": lambda s: s.staff,
    "merged_into_id": lambda s: s.winner,
    "source_doc_id": lambda s: s.document,
}
# همان نام در این فهرست‌ها شناسهٔ چیز دیگری است
_MEANS: Final[Mapping[tuple[str, str], Callable[[Site], str]]] = {
    ("core_api_key_list", "user_id"): lambda s: s.owner,
    ("core_approval_request_list", "requested_by"): lambda s: s.clerk,
    ("core_approval_request_list", "subject_id"): lambda s: s.matter,
    ("ledger_dimension_value_list", "parent_id"): lambda s: s.family,
    ("ledger_journal_list", "dimension_value_id"): lambda s: s.center,
}
# شناسهٔ درخواست و جلسهٔ پشتیبانی را هیچ شخصی نمی‌سازد؛ کارگاه در فاز ۵ می‌آید
UNFILTERED: Final = frozenset({"workshop_id", "impersonation_session_id", "request_id"})


# ---------------------------------------------------------------- یک شرکت از یک کسب‌وکار


@dataclass(frozen=True)
class Site:
    """همهٔ آنچه از یک شرکت با شناسه می‌شود خواست. نام و شرح هر چیزی که این‌جا ساخته می‌شود `mark` را دارد."""

    tenant: SeedTenant
    company: str
    mark: str
    ids: Mapping[str, str]
    more: Mapping[str, str]

    def __getitem__(self, kind: str) -> str:
        return self.company if kind in COMPANIES else self.ids[kind]

    def __getattr__(self, name: str) -> str:
        """شناسه‌هایی که هیچ مسیری نمی‌خواهد ولی بدنه یا پالایه‌ای می‌خواهد، مثل `owner`، `paper` و `winner`."""
        if name.startswith("_") or name not in self.more:
            raise AttributeError(name)
        return self.more[name]

    def name(self, n: str) -> str:
        return f"{self.mark} {n}"

    def free_code(self) -> str:
        return f"72{next(_CODES)}"

    def traces(self, *, of_company: bool = False) -> set[str]:
        """آنچه نباید در پاسخ دیگری دیده شود. `of_company`: برای شرکت دیگر همان کسب‌وکار، که مالک و نقش‌هایش یکی است."""
        if of_company:
            return {self.mark, self.company, self.group, *(self.ids[kind] for kind in OF_COMPANY - COMPANIES)}
        ids = {id for kind, id in self.ids.items() if kind not in CATALOGUES}
        more = {value for value in self.more.values() if len(value) == 36}
        return {self.mark, self.company, str(self.tenant.id)} | ids | more


def nobody(near: Site) -> Site:
    """همان شکل، با شناسه‌هایی که هیچ‌جا نیستند."""
    unknown: Mapping[str, str] = defaultdict(lambda: str(uuid4()))
    more = {name: str(uuid4()) for name in near.more} | {"rate_type": "no_such_rate"}
    return replace(near, company=str(uuid4()), ids=unknown, more=more, tenant=replace(near.tenant, ref=replace(
        near.tenant.ref, tenant_id=uuid4()
    )))  # fmt: skip


# ---------------------------------------------------------------- مسیر و درخواست


@dataclass(frozen=True)
class Operation:
    name: str
    method: str
    path: str
    policy: RoutePolicy
    query: frozenset[str]
    has_body: bool
    absent_first: bool  # نخستین مقدار با If-None-Match نوشته می‌شود

    @property
    def params(self) -> list[tuple[str, str]]:
        """(نوع، نام پارامتر)؛ نوع همان واژهٔ پیش از پارامتر است و برای پارامتری که شناسه نیست خالی می‌ماند."""
        parts = self.path.removeprefix("/api/v1/").split("/")
        found = []
        for before, part in itertools.pairwise(parts):
            if part.startswith("{"):
                name = part.strip("{}")
                kind = "drafts" if self.name in DRAFTS else before
                found.append(("" if name in FIXED.get("/".join(parts[:2]), {}) else kind, name))
        return found

    @property
    def kinds(self) -> set[str]:
        return {kind for kind, _ in self.params if kind}

    def refers_to(self, site: Site, elsewhere: Site) -> bool:
        """آیا بدنه یا پرس‌وجویش با رفتن از `site` به `elsewhere` عوض می‌شود؟"""
        made = [make[self.name] for make in (BODIES, QUERIES) if self.name in make]
        return any(make(site, "n") != make(replace(elsewhere, mark=site.mark), "n") for make in made)

    def asking(self, name: str, site: Site) -> dict[str, str]:
        """پالایهٔ `name` دربارهٔ دادهٔ `site`."""
        query = {name: _MEANS.get((self.name, name), FILTERS[name])(site)}
        # تنظیم‌های یک شعبه فقط همراه شرکتش پرسیده می‌شود
        return query | ({"company_id": site.company} if (self.name, name) == ("core_setting_list", "branch_id") else {})

    @property
    def writes(self) -> bool:
        return self.policy.tx is TxMode.WRITE

    def url(self, at: Site) -> str:
        fixed = FIXED.get("/".join(self.path.removeprefix("/api/v1/").split("/")[:2]), {})
        values = {name: at[kind] if kind else fixed[name] for kind, name in self.params}
        return self.path.format(**values)

    def request(self, at: Site, about: Site | None = None, **query: str) -> dict[str, Any]:
        """`at` شناسه‌های مسیر را می‌دهد و `about` شناسه‌های بدنه و پرس‌وجو را."""
        about, n = about or at, uuid4().hex[:10]
        params = (QUERIES[self.name](about, n) if self.name in QUERIES else {}) | query
        headers = {"Idempotency-Key": uuid4().hex} if self.policy.keyed else {}
        if self.method in {"PUT", "PATCH", "DELETE", "POST"}:
            headers |= {"If-None-Match": "*"} if self.absent_first else {"If-Match": '"1"'}
        request: dict[str, Any] = {"method": self.method, "url": self.url(at), "params": params, "headers": headers}
        if not self.has_body:
            return request
        body = BODIES[self.name](about, n)
        if isinstance(body, bytes):
            return request | {"content": body, "headers": headers | {"X-HK-File-Name": f"{n}.pdf"}}
        return request | {"json": body}


def operations(app: FastAPI) -> list[Operation]:
    """همهٔ مسیرهایی که گواهی می‌خواهند."""
    found = []
    for route, policy in api_routes(app):
        if policy is None or policy.public:
            continue
        flat = get_flat_dependant(route.dependant)
        found += [
            Operation(
                name=str(route.operation_id),
                method=method,
                path=route.path,
                policy=policy,
                query=frozenset(p.alias for p in flat.query_params),
                has_body=route.body_field is not None or policy.raw_body is not None,
                absent_first="If-None-Match" in {p.alias for p in flat.header_params},
            )
            for method in sorted(route.methods)
        ]
    return sorted(found, key=_order)


def _order(op: Operation) -> tuple[bool, bool, int, str]:
    """خواندن، نوشتن، پاک کردن؛ و آنچه نشست را می‌بندد پس از همه."""
    methods = ("GET", "POST", "PUT", "PATCH", "DELETE")
    closes = "logout" in op.path or "password" in op.path
    return closes, "/auth/" in op.path, methods.index(op.method), op.path


def new_session(db: Database, member: Member) -> UUID:
    """ردیف نشستی که یک شخص با آن وارد شده است؛ مسیرهای ورود و نشست آن را می‌خوانند."""
    values = {"owner": member.user_id, "tenant": member.tenant.tenant_id}
    with db.admin() as conn:
        row = conn.execute(_SESSION, values).fetchone()
    assert row is not None
    return UUID(str(row[0]))


# ---------------------------------------------------------------- دادهٔ یک شرکت، تا جای ممکن از راه همان مسیرها

# کارهایی که مالک با همان درخواست‌های بالا انجام می‌دهد؛ پاسخ ناموفق هر کدام آزمون را می‌شکند
OF_THE_TENANT: Final = (
    "core_role_create", "core_api_key_create", "core_custom_field_create", "core_data_request_create",
    "core_legal_hold_place", "core_schedule_create", "core_sod_rule_create", "core_member_invitation_create",
    "core_role_assignment_create", "core_support_access_grant", "core_webhook_endpoint_create", "core_export_request",
    "ledger_dimension_type_create", "ledger_rate_type_create",
)  # fmt: skip
OF_EACH_COMPANY: Final = (
    "core_branch_create", "core_device_create", "core_approval_policy_create", "core_attachment_create",
    "core_number_series_create",
    "ledger_account_create", "ledger_dimension_value_create", "ledger_dimension_value_create",
    "ledger_posting_rule_create", "rules_override_create",
    "core_attachment_link_create", "core_number_reservation_create",
)  # fmt: skip
# همان درخواست‌ها با این تفاوت، تا هر فهرست و هر پالایه ردیفی داشته باشد. مقدار تنظیم و وضعیت دوره در تاریخچه می‌ماند و
# خودش به جای نخست برمی‌گردد
_AGAIN: Final[tuple[tuple[str, Make], ...]] = (
    ("ledger_fiscal_period_status_set", lambda s, n: {}),
    ("ledger_fiscal_period_status_set", lambda s, n: {"to": "open"}),
    ("core_setting_update", lambda s, n: {}),
    ("core_setting_update", lambda s, n: {"level": "branch", "branch_id": s["branches"]}),
    ("core_setting_delete", lambda s, n: {}),
    ("core_setting_delete", lambda s, n: {"level": "branch", "branch_id": s["branches"]}),
    ("core_number_series_create", lambda s, n: {
        "scope": "device", "device_id": s["devices"], "device_code": "K1", "allocation": "device",
    }),
)  # fmt: skip
_AGAIN_WHOLE: Final[tuple[tuple[str, Make], ...]] = (
    ("ledger_exchange_rate_set", lambda s, n: {}),
    ("core_legal_hold_place", lambda s, n: {
        "scope": "subject", "company_id": None, "subject_type": "user", "subject_id": s.clerk,
    }),
)  # fmt: skip
_GROUP: Final = "SELECT id FROM ledger.account WHERE company_id = %(company)s AND code = '72'"
_VALUE: Final = "INSERT INTO ledger.dimension_value (dimension_type_id, slot, tenant_id, code, name, company_id"
_SAME: Final = "dimension_type_id, slot, tenant_id"
_FIRST: Final = "FROM ledger.dimension_value WHERE company_id = %(company)s ORDER BY id LIMIT 1"
_AFTER_ALL: Final[Mapping[str, str]] = {
    "rate_type": "SELECT code FROM ledger.rate_type WHERE tenant_id = %(tenant)s ORDER BY id DESC LIMIT 1",
    "winner": "SELECT id FROM ledger.dimension_value WHERE company_id = %(company)s ORDER BY id LIMIT 1",
    "merged": f"{_VALUE}, is_active, merged_into_id) SELECT {_SAME}, 'm-' || %(mark)s, %(mark)s, company_id, false, id"
    f" {_FIRST} RETURNING id",
    "family": f"{_VALUE}, is_group) SELECT {_SAME}, 'g-' || %(mark)s, %(mark)s, company_id, true {_FIRST} RETURNING id",
    "heir": f"{_VALUE}, parent_id) SELECT {_SAME}, 'h-' || %(mark)s, %(mark)s, company_id, id"
    " FROM ledger.dimension_value WHERE company_id = %(company)s AND is_group RETURNING id",
    "center": f"{_VALUE}) SELECT id, slot, tenant_id, 'c-' || %(mark)s, %(mark)s, %(company)s"
    " FROM ledger.dimension_type WHERE tenant_id = %(tenant)s AND code = 'cost_center' RETURNING id",
    "scanning": "UPDATE core.attachment SET status = 'scanning' WHERE company_id = %(company)s RETURNING id",
    "scanned": "UPDATE core.attachment SET status = 'clean', scanned_at = now(), av_engine = 'test'"
    " WHERE company_id = %(company)s RETURNING id",
}
_ENROLLED: Final = (
    "UPDATE core.device SET status = 'active', activated_at = now(), key_alg = 'ed25519',"
    " public_key = sha256(id::text::bytea), enrollment_code_hash = NULL, enrollment_expires_at = NULL"
    " WHERE company_id = %(company)s RETURNING id"
)
_SESSION: Final = (
    "INSERT INTO core.user_session (user_id, token_hash, active_tenant_id, client_kind, amr, idle_timeout_seconds,"
    " absolute_expires_at) VALUES (%(owner)s, sha256(uuidv7()::text::bytea), %(tenant)s, 'web', '{pwd}', 1800,"
    " now() + interval '1 day') RETURNING id"
)
# کار فرایندهای دیگر یا بخشی که هنوز مسیر ندارد: نشست، اعلان، تحویل webhook و محاسبهٔ ذخیره‌شده
_BY_OTHERS: Final[Mapping[str, str]] = {
    "sessions": _SESSION,
    "notice": "INSERT INTO core.notification (tenant_id, category, template_code, channel, recipient_user_id,"
    " rendered_body, status) VALUES (%(tenant)s, 'core.approval', 'core.approval_needed', 'in_app', %(owner)s,"
    " %(mark)s, 'sent') RETURNING id",
    "deliveries": "INSERT INTO core.webhook_delivery (tenant_id, endpoint_id, event_id) SELECT %(tenant)s, %(hook)s, id"
    " FROM core.outbox_event WHERE tenant_id = %(tenant)s LIMIT 1 RETURNING id",
    "security_event": "INSERT INTO core.auth_event (user_id, context_tenant_id, event) VALUES"
    " (%(owner)s, %(tenant)s, 'login_succeeded') RETURNING id",
    "scheduled": "INSERT INTO core.job (tenant_id, queue, kind, schedule_id) VALUES"
    " (%(tenant)s, 'default', 'core.test.report', %(schedule)s) RETURNING id",
    "impersonation": "INSERT INTO core.impersonation_session (tenant_id, grant_id, staff_id, staff_display_name,"
    " assertion_jti, token_hash, reason, ticket_ref, mode, expires_at) VALUES (%(tenant)s, %(grant)s, %(staff)s,"
    " %(mark)s, %(mark)s, sha256(uuidv7()::text::bytea), 'بررسی گزارش مشتری', 'T-1', 'read_only',"
    " now() + interval '1 hour') RETURNING id",
    "drafts": "INSERT INTO ledger.journal_draft (tenant_id, company_id, journal_date, description, created_by)"
    " VALUES (%(tenant)s, %(company)s, '2026-11-22', %(mark)s, %(owner)s) RETURNING id",
    "draft_lines": "INSERT INTO ledger.journal_draft_line (tenant_id, company_id, draft_id, line_no, account_id,"
    " branch_id, currency, exchange_rate, debit_txn, credit_txn, debit_base, credit_base) SELECT d.tenant_id,"
    " d.company_id, d.id, n, %(account)s, %(branch)s, 'IRR', 1, 7 * (2 - n), 7 * (n - 1), 7 * (2 - n), 7 * (n - 1)"
    " FROM ledger.journal_draft d, generate_series(1, 2) n WHERE d.company_id = %(company)s RETURNING draft_id",
    "snapshots": "INSERT INTO rules.calc_snapshot (tenant_id, company_id, calculator, engine_version, as_of_from,"
    " as_of_to, package_ids, value_ids, content, min_confidence) SELECT %(tenant)s, %(company)s, 'payroll.run_calc',"
    " %(version)s, '2026-04-01', '2026-04-30', ARRAY[package_id], ARRAY[id], '{}', 'high' FROM rules.param_value"
    " WHERE key = 'payroll.leave.hours_per_day' LIMIT 1 RETURNING id",
}


_IN_EACH_COMPANY: Final = frozenset({"drafts", "draft_lines", "snapshots"})


@dataclass
class Furnisher:
    """یک شرکت را با یک نمونه از هر چیز پر می‌کند."""

    db: Database
    api: httpx.AsyncClient  # مالک
    books: Books
    by_name: Mapping[str, Operation]

    async def furnish(self, mark: str, *, whole: bool) -> Site:
        tenant, company = self.books.tenant, self.books.company_id
        clerk = add_member(self.db, tenant, mark)
        role = new_role(self.db, tenant, "core.member.read", name=mark)
        assign(self.db, tenant, membership_of(self.db, tenant, clerk.user_id), role, company=[company])
        ids = self._run({"packages": "SELECT id FROM rules.package LIMIT 1"}, {"tenant": tenant.id})
        more = {
            "owner": str(tenant.owner.user_id), "clerk": str(clerk.user_id),
            "paper": str(PAPERS.new(tenant.owner).id), "staff": str(uuid4()), "matter": str(uuid4()),
        }  # fmt: skip
        site = Site(tenant, str(company), mark, ids, more)
        values = {"tenant": tenant.id, "company": company, "mark": mark, "version": __version__} | more
        self.look(site)
        more |= self._run({"group": _GROUP}, values)
        for name in (*OF_THE_TENANT, *OF_EACH_COMPANY) if whole else OF_EACH_COMPANY:
            answer = await self.api.request(**self.by_name[name].request(site))
            assert answer.is_success, f"{name}: {answer.status_code} {answer.text}"
            if name == "core_device_create":  # خود دستگاه با کلیدش ثبت نام می‌کند، نه مالک
                self._run({"device": _ENROLLED}, values)
            self.look(site)
        more |= self._run(_AFTER_ALL, values)
        for name, change in (*_AGAIN, *(_AGAIN_WHOLE if whole else ())):
            answer = await self.api.request(
                **_changed(self.by_name[name].request(site), change(site, uuid4().hex[:10]))
            )
            assert answer.is_success, f"{name} again: {answer.status_code} {answer.text}"
        self.look(site)
        if whole:  # زنجیرهٔ ممیزی را کارگر می‌سنجد
            async with self.books.write() as uow:
                assert await AuditService().create_checkpoint(uow)
        matter = subject(
            tenant, None, subject_type="ledger.fiscal_period", company_id=company, subject_id=UUID(more["matter"])
        )
        await submit(clerk, matter)
        rent, account = self.books.account(RENT), UUID(ids["accounts"])
        used = {rent: {"dim2": UUID(more["center"])}}  # هزینهٔ اجاره مرکز هزینه می‌پذیرد
        paper = self.books.post(date(2026, 11, 22), [(rent, 5000, 0), (rent, 0, 5000)], dimensions=used)
        more["document"] = self._from_a_document(paper)
        self.books.post(date(2026, 11, 22), [(account, 5000, 0), (account, 0, 5000)])
        rows = {name: sql for name, sql in _BY_OTHERS.items() if whole or name in _IN_EACH_COMPANY}
        made = self._run(
            rows,
            values | {
                "hook": ids["endpoints"], "account": ids["accounts"], "branch": ids["branches"],
                "schedule": ids["schedules"], "grant": ids["support-access-grants"],
            },
        )  # fmt: skip
        for name in ("draft_lines", "security_event", "scheduled", "impersonation"):
            made.pop(name, None)
        if whole:
            more["notice"] = made.pop("notice")
        self.look(site)
        ids |= made
        missing = {kind for kind in TABLES if kind not in ids}
        assert not missing, f"the matrix has no row for {sorted(missing)}"
        return site

    def _from_a_document(self, journal: UUID) -> str:
        """این سند از برگهٔ یک ماژول آمده است؛ ماژول‌هایی که سند می‌زنند در فازهای بعدند."""
        with self.db.admin() as conn:
            conn.execute("SET session_replication_role = replica")
            conn.execute(
                "UPDATE ledger.journal SET source_doc_type = 'sales.invoice', source_doc_id = id WHERE id = %s",
                (journal,),
            )
        return str(journal)

    def _run(self, statements: Mapping[str, str], values: Mapping[str, Any]) -> dict[str, str]:
        with self.db.admin() as conn:
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(values["tenant"]),))
            found = {name: conn.execute(sql, values).fetchone() for name, sql in statements.items()}
        assert all(found.values()), found
        return {name: str(row[0]) for name, row in found.items() if row is not None}

    def look(self, site: Site) -> None:
        """تازه‌ترین ردیف هر جدول."""
        assert isinstance(site.ids, dict)
        values = {"tenant": site.tenant.id, "company": site.company}
        with self.db.admin() as conn:
            for kind, (table, where) in TABLES.items():
                sql = f"SELECT id FROM {table} WHERE tenant_id = %(tenant)s AND {where} ORDER BY id DESC LIMIT 1"
                row = conn.execute(sql, values).fetchone()
                if row is not None:
                    site.ids[kind] = str(row[0])


def _changed(request: dict[str, Any], change: Mapping[str, Any]) -> dict[str, Any]:
    """همان درخواست با چند مقدار دیگر، در بدنه یا اگر بدنه ندارد در پرس‌وجو."""
    place = "json" if "json" in request else "params"
    return request | {place: request[place] | change}


def footprint(db: Database, column: str, value: UUID | str) -> dict[str, str]:
    """اثر انگشت همهٔ ردیف‌هایی که `column` (مثل `tenant_id`) آن‌ها `value` است، جدول به جدول."""
    tables = (
        "SELECT format('%%I.%%I', n.nspname, c.relname) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = %s AND NOT a.attisdropped"
        " WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition AND c.relpersistence = 'p' ORDER BY 1"
    )
    with db.admin() as conn:
        names = [str(row[0]) for row in conn.execute(tables, (column,))]
        assert len(names) > 100, names  # اگر پرس‌وجوی بالا چیزی نیابد، «چیزی عوض نشد» بی‌معناست
        return {
            name: str(conn.execute(
                f"SELECT md5(coalesce(string_agg(t::text, '|' ORDER BY t::text), '')) FROM {name} t"
                f" WHERE {column} = %s", (value,),
            ).fetchone()) for name in names
        }  # fmt: skip
