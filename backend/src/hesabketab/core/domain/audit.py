"""راستی‌آزمای مستقل زنجیرهٔ ممیزی (۰۲ §۵.۷، INV-AUD-04): پایتون خالص، بی هیچ پرس‌وجو و بی هیچ تابع SQL.

دو پیاده‌سازی جدا همان قالب `hkaudit1` را می‌سازند: `core.audit_verify` در پایگاه داده و این فایل. اگر یکی خراب یا
دست‌کاری شود، دیگری ناهمخوانی را نشان می‌دهد؛ پس این‌جا هیچ مقداری از تابع‌های SQL گرفته نمی‌شود.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, fields
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from ipaddress import IPv4Address, IPv4Interface, IPv6Address, IPv6Interface, ip_interface
from typing import Any
from uuid import UUID

__all__ = [
    "AUDIT_FORMAT",
    "AuditRow",
    "ChainHead",
    "ChainProblem",
    "ChainVerifier",
    "ExportFileError",
    "ProblemKind",
    "Verdict",
    "canonical_text",
    "export_footer",
    "export_header",
    "export_row",
    "genesis_hash",
    "ip_text",
    "row_hash",
    "verify_chain",
    "verify_file",
]

AUDIT_FORMAT = "hkaudit1"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND = timedelta(microseconds=1)

type IpValue = IPv4Address | IPv6Address | IPv4Interface | IPv6Interface


@dataclass(frozen=True, slots=True)
class AuditRow:
    """یک ردیف `core.audit_log` با همان مقدارهای ذخیره‌شده؛ `details` همان متن است، نه JSON خوانده‌شده."""

    tenant_id: UUID
    chain_no: int
    seq: int
    id: UUID
    occurred_at: datetime
    recorded_at: datetime
    actor_kind: str
    actor_user_id: UUID | None
    act_staff_id: UUID | None
    impersonation_session_id: UUID | None
    session_id: UUID | None
    api_key_id: UUID | None
    device_id: UUID | None
    request_id: str | None
    ip: IpValue | None
    user_agent: str | None
    action: str
    resource_type: str | None
    resource_id: UUID | None
    company_id: UUID | None
    branch_id: UUID | None
    outcome: str
    reason: str | None
    details: str
    details_sha256: bytes
    prev_hash: bytes
    row_hash: bytes


class ProblemKind(StrEnum):
    MISSING_PREDECESSOR = "missing_predecessor"  # ردیف پیش از آغاز بازه نیست
    CHECKPOINT = "checkpoint_mismatch"  # hash ثبت‌شده در checkpoint با ردیف نمی‌خواند، یا ردیف آن دیگر نیست
    GAP = "gap"  # این seq باید می‌بود
    OUT_OF_ORDER = "out_of_order"  # ردیف تکراری یا جابه‌جا؛ در پایگاه داده ممکن نیست، در فایل خروجی چرا
    WRONG_CHAIN = "wrong_chain"  # ردیف مستأجر یا زنجیرهٔ دیگر
    PREV_HASH = "prev_hash_mismatch"
    DETAILS = "details_hash_mismatch"
    ROW_HASH = "row_hash_mismatch"
    HEAD = "head_mismatch"  # سر زنجیره با آخرین ردیف نمی‌خواند: انتها حذف یا افزوده شده است


@dataclass(frozen=True, slots=True, order=True)
class ChainProblem:
    seq: int
    problem: str


@dataclass(frozen=True, slots=True)
class ChainHead:
    """سر زنجیره. `ChainHead(0, None)` یعنی ردیف سر اصلاً نیست."""

    last_seq: int
    last_hash: bytes | None


def _encoded(value: object) -> str:
    """طول به نویسه (نقطهٔ کد) است، نه بایت؛ NULL از متن خالی جداست."""
    if value is None:
        return "~;"
    text = str(value)
    return f"{len(text)}:{text};"


def _utf8(text: str) -> bytes:
    """نیمهٔ تنهای surrogate در پایگاه داده جا نمی‌گیرد ولی در فایل دست‌کاری‌شده ممکن است؛ باید hash نادرست بدهد، نه خطا."""
    return text.encode("utf-8", "surrogatepass")


def _microseconds(moment: datetime) -> int:
    return (moment - _EPOCH) // _MICROSECOND


def ip_text(value: IpValue) -> str:
    """نشانی به شکل `host(inet)` پایگاه داده؛ `str` پایتون برای IPv4 درون IPv6 شکل دیگری دارد."""
    packed = value.packed
    if len(packed) == 4:  # noqa: PLR2004 — IPv4
        return ".".join(map(str, packed))
    words = [int.from_bytes(packed[i : i + 2]) for i in range(0, 16, 2)]
    start, length = _longest_zero_run(words)
    # ::a.b.c.d و ::ffff:a.b.c.d
    dotted = start == 0 and (length == 6 or (length == 5 and words[5] == 0xFFFF))  # noqa: PLR2004
    tail = [".".join(map(str, packed[12:]))] if dotted else [f"{w:x}" for w in words[6:]]
    parts = [f"{w:x}" for w in words[:6]] + tail
    if length < 2:  # noqa: PLR2004 — یک صفر تنها کوتاه نمی‌شود
        return ":".join(parts)
    return ":".join(parts[:start]) + "::" + ":".join(parts[start + length :])


def _longest_zero_run(words: list[int]) -> tuple[int, int]:
    best = (0, 0)
    start = None
    for index, word in enumerate([*words, 1]):
        if word == 0:
            start = index if start is None else start
        elif start is not None:
            best = max(best, (start, index - start), key=lambda run: run[1])
            start = None
    return best


def genesis_hash(tenant_id: UUID, chain_no: int = 0) -> bytes:
    return hashlib.sha256(f"hk-audit-genesis:{tenant_id}:{chain_no}".encode()).digest()


def canonical_text(row: AuditRow) -> str:
    """رشتهٔ متعارف `hkaudit1`؛ ترتیب فیلدها بخشی از قالب است."""
    values = (
        row.tenant_id,
        row.chain_no,
        row.seq,
        row.id,
        _microseconds(row.occurred_at),
        _microseconds(row.recorded_at),
        row.actor_kind,
        row.actor_user_id,
        row.act_staff_id,
        row.impersonation_session_id,
        row.session_id,
        row.api_key_id,
        row.device_id,
        row.request_id,
        None if row.ip is None else ip_text(row.ip),
        row.user_agent,
        row.action,
        row.resource_type,
        row.resource_id,
        row.company_id,
        row.branch_id,
        row.outcome,
        row.reason,
        row.details_sha256.hex(),
    )
    return f"{AUDIT_FORMAT};" + "".join(map(_encoded, values))


def row_hash(row: AuditRow) -> bytes:
    return hashlib.sha256(row.prev_hash + _utf8(canonical_text(row))).digest()


class ChainVerifier:
    """راستی‌آزمایی جریانی: ردیف‌ها یکی‌یکی به ترتیب `seq` می‌آیند، پس زنجیرهٔ میلیونی حافظه نمی‌گیرد.

    بازهٔ `from_seq > 1` به hash ردیف پیشین نیاز دارد (`prev_hash`). `checkpoints` نگاشت seq به hash ثبت‌شده است.
    """

    def __init__(
        self,
        tenant_id: UUID,
        chain_no: int = 0,
        *,
        from_seq: int = 1,
        to_seq: int | None = None,
        prev_hash: bytes | None = None,
        checkpoints: Iterable[tuple[int, bytes]] = (),
    ) -> None:
        self._tenant_id, self._chain_no = tenant_id, chain_no
        self._to_seq = to_seq
        self._expected = from_seq
        self._prev = genesis_hash(tenant_id, chain_no) if from_seq == 1 else prev_hash
        self._pending: dict[int, set[bytes]] = {}
        self.rows = 0
        self.problems: list[ChainProblem] = []
        for seq, stored in checkpoints:
            if seq >= from_seq - 1:
                self._pending.setdefault(seq, set()).add(stored)
        if self._prev is None:
            self._report(from_seq - 1, ProblemKind.MISSING_PREDECESSOR)
        elif from_seq > 1:
            self._compare_checkpoint(from_seq - 1, self._prev)

    @property
    def last_seq(self) -> int:
        """آخرین seq دیده‌شده (یا ردیف پیش از آغاز بازه)."""
        return self._expected - 1

    @property
    def last_hash(self) -> bytes | None:
        return self._prev

    def feed(self, row: AuditRow) -> None:
        self.rows += 1
        if self._prev is None:  # بی ردیف پیشین، بازه سنجیدنی نیست
            return
        if (row.tenant_id, row.chain_no) != (self._tenant_id, self._chain_no):
            self._report(row.seq, ProblemKind.WRONG_CHAIN)
        if row.seq > self._expected:
            self._report(self._expected, ProblemKind.GAP)
        elif row.seq < self._expected:
            self._report(row.seq, ProblemKind.OUT_OF_ORDER)
        if row.prev_hash != self._prev:
            self._report(row.seq, ProblemKind.PREV_HASH)
        if hashlib.sha256(_utf8(row.details)).digest() != row.details_sha256:
            self._report(row.seq, ProblemKind.DETAILS)
        if row_hash(row) != row.row_hash:
            self._report(row.seq, ProblemKind.ROW_HASH)
        self._compare_checkpoint(row.seq, row.row_hash)
        self._prev, self._expected = row.row_hash, max(self._expected, row.seq + 1)

    def finish(self, head: ChainHead | None = None) -> list[ChainProblem]:
        """پایان جریان. بی `head` حذف انتهای زنجیره فقط با checkpoint دیده می‌شود؛ فراخوان باید آن را بدهد."""
        if self._prev is None:
            return sorted(self.problems)
        to_seq = self._to_seq
        to_head = to_seq is None or (head is not None and to_seq >= head.last_seq)
        for seq in self._pending:  # ردیفی که checkpoint دارد و در جریان نبود
            if to_head or (to_seq is not None and seq <= to_seq):
                self._report(seq, ProblemKind.CHECKPOINT)
        self._pending = {}
        if to_head and head is not None:
            if head.last_seq != self.last_seq or (head.last_hash is not None and head.last_hash != self._prev):
                self._report(head.last_seq, ProblemKind.HEAD)
        elif to_seq is not None and self._expected <= to_seq:
            self._report(self._expected, ProblemKind.GAP)
        return sorted(self.problems)

    def _compare_checkpoint(self, seq: int, actual: bytes) -> None:
        stored = self._pending.pop(seq, None)
        if stored is not None and stored != {actual}:
            self._report(seq, ProblemKind.CHECKPOINT)

    def _report(self, seq: int, kind: ProblemKind) -> None:
        self.problems.append(ChainProblem(seq, kind.value))


def verify_chain(
    rows: Iterable[AuditRow],
    tenant_id: UUID,
    chain_no: int = 0,
    *,
    from_seq: int = 1,
    to_seq: int | None = None,
    prev_hash: bytes | None = None,
    checkpoints: Mapping[int, bytes] | Iterable[tuple[int, bytes]] = (),
    head: ChainHead | None = None,
) -> list[ChainProblem]:
    """فهرست خالی یعنی زنجیره سالم است. نتیجه با `core.audit_verify` همان بازه یکی است (INV-AUD-04)."""
    pairs = checkpoints.items() if isinstance(checkpoints, Mapping) else checkpoints
    verifier = ChainVerifier(
        tenant_id, chain_no, from_seq=from_seq, to_seq=to_seq, prev_hash=prev_hash, checkpoints=pairs
    )
    for row in rows:
        verifier.feed(row)
    return verifier.finish(head)


@dataclass(frozen=True, slots=True)
class Verdict:
    """نتیجهٔ سنجش یک زنجیرهٔ کامل یا یک فایل خروجی."""

    tenant_id: UUID
    rows: int
    from_seq: int
    last_seq: int
    problems: tuple[ChainProblem, ...]


# ---------------------------------------------------------------- فایل خروجی: هر سطر یک شیء JSON

_HASHES = ("details_sha256", "prev_hash", "row_hash")
_MOMENTS = ("occurred_at", "recorded_at")
_NUMBERS = ("chain_no", "seq")
_TEXTS = ("actor_kind", "request_id", "user_agent", "action", "resource_type", "outcome", "reason", "details")
_REQUIRED = ("tenant_id", "id", *_MOMENTS, "actor_kind", "action", "outcome", "details", *_HASHES)


class ExportFileError(Exception):
    """فایل خروجی ممیزی خوانده نمی‌شود: ناقص است، قالبش شناخته نیست یا سطری از آن JSON نیست."""


def export_header(tenant_id: UUID, *, from_seq: int, prev_hash: bytes | None, exported_at: datetime) -> bytes:
    return _json_line(
        {
            "type": "header",
            "format": AUDIT_FORMAT,
            "tenant_id": tenant_id,
            "chain_no": 0,
            "from_seq": from_seq,
            "prev_hash": _hex(prev_hash),
            "exported_at": exported_at,
        }
    )


def export_row(row: AuditRow) -> bytes:
    """همهٔ فیلدها با متن متعارف: گیرنده با `sha256(prev_hash + canonical)` همان `row_hash` را می‌سازد."""
    values = {f.name: getattr(row, f.name) for f in fields(row)}
    values |= {name: values[name].hex() for name in _HASHES}
    return _json_line({"type": "row", **values, "canonical": canonical_text(row)})


def export_footer(
    *, rows: int, to_seq: int | None, head: ChainHead | None, checkpoints: Iterable[tuple[int, bytes]], more: bool
) -> bytes:
    """`to_seq` خالی یعنی خروجی تا سر زنجیره است و `head` همراه آن می‌آید؛ `more` یعنی ردیف‌های بعدی در خروجی دیگری‌اند."""
    return _json_line(
        {
            "type": "footer",
            "rows": rows,
            "to_seq": to_seq,
            "head": None if head is None else {"last_seq": head.last_seq, "last_hash": _hex(head.last_hash)},
            "checkpoints": [{"seq": seq, "row_hash": stored.hex()} for seq, stored in checkpoints],
            "more": more,
        }
    )


def verify_file(lines: Iterable[bytes]) -> Verdict:
    """فایل خروجی را بی پایگاه داده می‌سنجد. متن متعارف درون فایل معتبر فرض نمی‌شود و از خود فیلدها از نو ساخته می‌شود."""
    header, items, footer = _parts(lines)
    rows = []
    for number, item in enumerate(items, start=2):
        try:
            rows.append((_imported(item), item["canonical"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise ExportFileError(f"line {number} is not an audit row ({type(exc).__name__})") from None
    try:
        verifier = ChainVerifier(
            UUID(header["tenant_id"]),
            _number(header["chain_no"]),
            from_seq=_number(header["from_seq"]),
            to_seq=None if footer["to_seq"] is None else _number(footer["to_seq"]),
            prev_hash=_bytes(header["prev_hash"]),
            checkpoints=[(_number(c["seq"]), bytes.fromhex(c["row_hash"])) for c in footer["checkpoints"]],
        )
        stored = footer["head"]
        head = None if stored is None else ChainHead(_number(stored["last_seq"]), _bytes(stored["last_hash"]))
        announced = _number(footer["rows"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ExportFileError(f"invalid header or footer ({type(exc).__name__})") from None
    for row, _ in rows:
        verifier.feed(row)
    problems = verifier.finish(head)
    problems += [ChainProblem(row.seq, "canonical_mismatch") for row, text in rows if text != canonical_text(row)]
    if len(rows) != announced:
        problems.append(ChainProblem(verifier.last_seq, "row_count_mismatch"))
    return Verdict(UUID(header["tenant_id"]), len(rows), header["from_seq"], verifier.last_seq, tuple(sorted(problems)))


def _parts(lines: Iterable[bytes]) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for number, line in enumerate(lines, start=1):
        try:
            item = json.loads(line)
        except ValueError:
            raise ExportFileError(f"line {number} is not JSON") from None
        if not isinstance(item, dict):
            raise ExportFileError(f"line {number} is not a JSON object")
        items.append(item)
    kinds = [item.get("type") for item in items]
    if len(items) < 2 or kinds != ["header", *["row"] * (len(items) - 2), "footer"]:  # noqa: PLR2004
        raise ExportFileError("the file is incomplete: it needs a header line, row lines and a footer line")
    if items[0].get("format") != AUDIT_FORMAT:
        raise ExportFileError(f"unknown format {items[0].get('format')!r}")
    return items[0], items[1:-1], items[-1]


def _imported(item: Mapping[str, Any]) -> AuditRow:
    values: dict[str, Any] = {}
    for name in (f.name for f in fields(AuditRow)):
        raw = item[name]
        if name in _NUMBERS:
            values[name] = _number(raw)
        elif raw is None and name not in _REQUIRED:
            values[name] = None
        elif not isinstance(raw, str):
            raise TypeError(name)
        elif name in _HASHES:
            values[name] = bytes.fromhex(raw)
        elif name in _MOMENTS:
            moment = datetime.fromisoformat(raw)
            values[name] = moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment
        elif name == "ip":
            values[name] = ip_interface(raw)
        else:
            values[name] = raw if name in _TEXTS else UUID(raw)
    return AuditRow(**values)


def _number(value: object) -> int:
    if type(value) is not int:
        raise TypeError("not an integer")
    return value


def _hex(value: bytes | None) -> str | None:
    return None if value is None else value.hex()


def _bytes(value: str | None) -> bytes | None:
    return None if value is None else bytes.fromhex(value)


def _json_line(value: Mapping[str, Any]) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=_plain).encode() + b"\n"


def _plain(value: object) -> str:
    if isinstance(value, datetime):
        # همیشه با میکروثانیه: hash به همین دقت وابسته است
        return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
    return str(value)  # UUID و نشانی IP
