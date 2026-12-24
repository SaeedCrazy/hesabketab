"""INV-AUD-04: دو راستی‌آزمای مستقل، ردیف‌های تصادفی و دست‌کاری تصادفی.

`core.audit_verify` و `verify_chain` هیچ کد مشترکی ندارند. این‌جا هر دو روی یک زنجیرهٔ واقعی پایگاه داده باید دقیقاً همان
ناهمخوانی‌ها را بگویند، و هیچ تغییری در ردیف‌ها یا سر زنجیره بی‌صدا نماند.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from ipaddress import IPv4Address, IPv6Address, ip_address
from itertools import pairwise
from typing import Any
from uuid import UUID

import pytest
from hypothesis import HealthCheck, assume, example, given, settings
from hypothesis import strategies as st
from tests.support.audit import Conn, StoredChain, as_app, read_chain, sql_problems, tamper
from tests.support.database import Database
from tests.support.tenants import SeedTenant

from hesabketab.core.domain.audit import (
    AuditRow,
    ChainHead,
    canonical_text,
    export_footer,
    export_header,
    export_row,
    genesis_hash,
    ip_text,
    row_hash,
    verify_chain,
    verify_file,
)

DB = settings(suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
# طول به نقطهٔ کد است: ایموجی، نیم‌فاصله، اعراب و خود جداکننده‌های قالب
TEXT = st.text(
    st.one_of(
        st.sampled_from("\u200c\u200f\u202e\u064b\u0622\u200dبپ۰٤;:~😀👨\\\"' \t"),
        st.characters(blacklist_categories=["Cs"], blacklist_characters="\x00"),
    ),
    max_size=30,
)
MOMENT = st.datetimes(datetime(1300, 1, 1), datetime(2900, 1, 1), timezones=st.just(UTC))  # noqa: DTZ001
MAPPED = st.integers(0, 2**32 - 1).map(lambda n: IPv6Address((0xFFFF << 32) + n))
SPARSE = st.lists(st.sampled_from([0, 0, 0, 1, 0xFFFF]), min_size=8, max_size=8).map(
    lambda words: IPv6Address(b"".join(w.to_bytes(2) for w in words))
)
ADDRESS = st.one_of(st.ip_addresses(v=4), st.ip_addresses(v=6), MAPPED, SPARSE)
DETAILS = st.dictionaries(TEXT, st.one_of(TEXT, st.integers(), st.none(), st.booleans()), max_size=3).map(
    lambda value: json.dumps(value, ensure_ascii=False)
)
ENTRY = st.fixed_dictionaries(
    {
        "occurred_at": MOMENT,
        "actor_kind": st.sampled_from(["user", "system", "device", "assistant"]),
        "session_id": st.none() | st.uuids(),
        "api_key_id": st.none() | st.uuids(),
        "device_id": st.none() | st.uuids(),
        "request_id": st.none() | TEXT,
        "ip": st.none() | ADDRESS,
        "user_agent": st.none() | TEXT,
        "action": st.sampled_from(["core.member.update", "ledger.journal.post", "a.b.c.d.e"]),
        "resource_type": st.none() | TEXT,
        "resource_id": st.none() | st.uuids(),
        "company_id": st.none() | st.uuids(),
        "branch_id": st.none() | st.uuids(),
        "outcome": st.sampled_from(["success", "denied", "failed"]),
        "reason": st.none() | TEXT,
        "details": DETAILS,
    }
)
HASH = st.binary(min_size=32, max_size=32)
# هر ستونی که دست‌کاری می‌شود با مقدارهایی که CHECKهای جدول می‌پذیرند
FIELDS: dict[str, st.SearchStrategy[Any]] = {
    "id": st.uuids(),
    "occurred_at": MOMENT,
    "recorded_at": MOMENT,
    "session_id": st.none() | st.uuids(),
    "request_id": st.none() | TEXT,
    "ip": st.none() | ADDRESS,
    "user_agent": st.none() | TEXT,
    "action": st.sampled_from(["core.member.update", "ledger.journal.delete"]),
    "resource_type": st.none() | TEXT,
    "resource_id": st.none() | st.uuids(),
    "company_id": st.none() | st.uuids(),
    "outcome": st.sampled_from(["success", "denied", "failed"]),
    "reason": st.none() | TEXT,
    "details": DETAILS,
    "details_sha256": HASH,
    "prev_hash": HASH,
    "row_hash": HASH,
}


@dataclass(frozen=True)
class Tamper:
    """یک دست‌کاری. `at` و `other` جای ردیف در زنجیره‌اند (به پیمانهٔ شمار ردیف‌ها)."""

    kind: str
    at: int = 0
    other: int = 0
    field: str = ""
    value: Any = None

    def apply(self, conn: Conn, tenant_id: UUID) -> None:
        rows = read_chain(conn, tenant_id).rows
        if rows:
            _TAMPERS[self.kind](self, conn, tenant_id, rows[self.at % len(rows)], rows[self.other % len(rows)])


def _change(t: Tamper, conn: Conn, tenant_id: UUID, row: AuditRow, _: AuditRow) -> None:
    tamper(
        conn, f"UPDATE core.audit_log SET {t.field} = %s WHERE tenant_id = %s AND seq = %s", t.value, tenant_id, row.seq
    )


def _delete(_: Tamper, conn: Conn, tenant_id: UUID, row: AuditRow, __: AuditRow) -> None:
    tamper(conn, "DELETE FROM core.audit_log WHERE tenant_id = %s AND seq = %s", tenant_id, row.seq)


def _cut_tail(_: Tamper, conn: Conn, tenant_id: UUID, row: AuditRow, __: AuditRow) -> None:
    tamper(conn, "DELETE FROM core.audit_log WHERE tenant_id = %s AND seq >= %s", tenant_id, row.seq)


def _swap(_: Tamper, conn: Conn, tenant_id: UUID, row: AuditRow, other: AuditRow) -> None:
    move = "UPDATE core.audit_log SET seq = %s WHERE tenant_id = %s AND id = %s"
    tamper(conn, move, 10**9, tenant_id, row.id)
    tamper(conn, move, row.seq, tenant_id, other.id)
    tamper(conn, move, other.seq, tenant_id, row.id)


def _append_copy(_: Tamper, conn: Conn, tenant_id: UUID, row: AuditRow, __: AuditRow) -> None:
    """ردیف تکراری در انتها، با سری که آن را می‌پذیرد."""
    tamper(
        conn,
        "INSERT INTO core.audit_log SELECT (jsonb_populate_record(a, jsonb_build_object('id', uuidv7(), 'seq',"
        " (SELECT max(seq) + 1 FROM core.audit_log WHERE tenant_id = a.tenant_id)))).*"
        " FROM core.audit_log a WHERE tenant_id = %s AND seq = %s",
        tenant_id,
        row.seq,
    )
    _head_to_last(conn, tenant_id)


def _move_head(t: Tamper, conn: Conn, tenant_id: UUID, *_: AuditRow) -> None:
    sql = "UPDATE core.audit_chain_head SET last_seq = greatest(0, last_seq + %s) WHERE tenant_id = %s"
    tamper(conn, sql, t.other % 5 - 2, tenant_id)


def _drop_head(_: Tamper, conn: Conn, tenant_id: UUID, *__: AuditRow) -> None:
    tamper(conn, "DELETE FROM core.audit_chain_head WHERE tenant_id = %s", tenant_id)


def _rewind(t: Tamper, conn: Conn, tenant_id: UUID, row: AuditRow, other: AuditRow) -> None:
    """حذف انتها همراه با عقب‌بردن سر: فقط checkpoint یا لنگر بیرونی آن را نشان می‌دهد."""
    _cut_tail(t, conn, tenant_id, row, other)
    _head_to_last(conn, tenant_id)


def _rehash(t: Tamper, conn: Conn, tenant_id: UUID, row: AuditRow, _: AuditRow) -> None:
    """بازنویسی کامل: یک ردیف عوض می‌شود و همهٔ hashهای پس از آن درست حساب می‌شوند."""
    chain = read_chain(conn, tenant_id)
    previous = row.prev_hash
    for current in chain.rows:
        if current.seq < row.seq:
            continue
        changed = replace(current, prev_hash=previous, reason="بازنویسی" if current.seq == row.seq else current.reason)
        previous = row_hash(changed)
        tamper(
            conn,
            "UPDATE core.audit_log SET reason = %s, prev_hash = %s, row_hash = %s WHERE tenant_id = %s AND seq = %s",
            changed.reason, changed.prev_hash, previous, tenant_id, current.seq,
        )  # fmt: skip
    _head_to_last(conn, tenant_id)


def _head_to_last(conn: Conn, tenant_id: UUID) -> None:
    tamper(
        conn,
        "UPDATE core.audit_chain_head h SET last_seq = a.seq, last_hash = a.row_hash FROM"
        " (SELECT seq, row_hash FROM core.audit_log WHERE tenant_id = %s ORDER BY seq DESC LIMIT 1) a"
        " WHERE h.tenant_id = %s",
        tenant_id,
        tenant_id,
    )


_TAMPERS: dict[str, Callable[[Tamper, Conn, UUID, AuditRow, AuditRow], None]] = {
    "change": _change,
    "delete": _delete,
    "cut_tail": _cut_tail,
    "swap": _swap,
    "append_copy": _append_copy,
    "move_head": _move_head,
    "drop_head": _drop_head,
    "rewind": _rewind,
    "rehash": _rehash,
}
# پس از این‌ها خود زنجیره درست است و فقط چیزی بیرون از آن (checkpoint، لنگر) دروغ را نشان می‌دهد
CONSISTENT_REWRITES = frozenset({"rewind", "rehash"})
PLACE = st.integers(0, 40)
CHANGE = st.sampled_from(sorted(FIELDS)).flatmap(
    lambda name: st.builds(Tamper, st.just("change"), at=PLACE, field=st.just(name), value=FIELDS[name])
)
TAMPER = CHANGE | st.builds(Tamper, st.sampled_from(sorted(_TAMPERS.keys() - {"change"})), at=PLACE, other=PLACE)


class _Rollback(Exception):  # noqa: N818
    pass


def in_rolled_back_chain(
    db: Database, tenant: SeedTenant, entries: Sequence[dict[str, Any]], marks: set[int], check: Callable[[Conn], None]
) -> None:
    """ردیف‌ها با نقش برنامه نوشته می‌شوند (پس تریگر مهرشان می‌کند) و پس از بررسی همه برمی‌گردد."""
    with db.admin() as conn:
        try:
            with conn.transaction():
                for index, entry in enumerate(entries):
                    user = tenant.owner.user_id if entry["actor_kind"] in {"user", "assistant"} else None
                    values = entry | {"tenant_id": tenant.id, "actor_user_id": user}
                    columns = ", ".join(values)
                    with as_app(conn, tenant.id):
                        conn.execute(
                            f"INSERT INTO core.audit_log ({columns}) VALUES ({', '.join(['%s'] * len(values))})",
                            tuple(values.values()),
                        )
                        if index in marks:
                            conn.execute("SELECT core.audit_checkpoint_create()")
                check(conn)
                raise _Rollback
        except _Rollback:
            pass


@pytest.mark.db
@pytest.mark.inv("INV-AUD-04")
@given(entries=st.lists(ENTRY, min_size=1, max_size=6))
@DB
def test_audit_canonical_encoding(db: Database, tenant_a: SeedTenant, entries: list[dict[str, Any]]) -> None:
    """رشتهٔ متعارف و hash هر ردیف در پایتون همان است که تریگر پایگاه داده ساخته است."""

    def check(conn: Conn) -> None:
        chain = read_chain(conn, tenant_a.id)
        found = conn.execute(
            "SELECT core.audit_canonical(a), core.audit_field(host(ip)) FROM core.audit_log a WHERE tenant_id = %s"
            " ORDER BY seq",
            (tenant_a.id,),
        ).fetchall()
        assert [text for text, _ in found] == [canonical_text(row) for row in chain.rows]
        assert [row.row_hash for row in chain.rows] == [row_hash(row) for row in chain.rows]
        assert chain.rows[-len(entries)].ip == entries[0]["ip"]  # چیزی در راه عوض نشده است

    in_rolled_back_chain(db, tenant_a, entries, set(), check)


@pytest.mark.db
@pytest.mark.inv("INV-AUD-04")
@given(
    entries=st.lists(ENTRY, min_size=1, max_size=8),
    marks=st.sets(st.integers(0, 7), max_size=3),
    tampers=st.lists(TAMPER, max_size=3),
    window=st.tuples(st.integers(1, 12), st.none() | st.integers(0, 14)),
)
@example(entries=[{"actor_kind": "system", "action": "a.b", "details": "{}"}] * 3, marks={1}, tampers=[Tamper("rewind", at=1)], window=(1, None))  # noqa: E501 # fmt: skip
@DB
def test_inv_aud_04_sql_equals_python(
    db: Database,
    tenant_a: SeedTenant,
    entries: list[dict[str, Any]],
    marks: set[int],
    tampers: list[Tamper],
    window: tuple[int, int | None],
) -> None:
    def check(conn: Conn) -> None:
        clean = read_chain(conn, tenant_a.id)
        assert clean.problems() == sql_problems(conn, tenant_a.id) == []
        for one in tampers:
            one.apply(conn, tenant_a.id)
        found = read_chain(conn, tenant_a.id)
        problems = found.problems()
        assert problems == sql_problems(conn, tenant_a.id)
        assert found.problems(*window) == sql_problems(conn, tenant_a.id, *window)
        if (found.rows, found.head) == (clean.rows, clean.head):
            assert problems == []
        elif not CONSISTENT_REWRITES & {t.kind for t in tampers}:
            assert problems != []

    in_rolled_back_chain(db, tenant_a, entries, marks, check)


@pytest.mark.db
@pytest.mark.inv("INV-AUD-04")
@given(
    entries=st.lists(ENTRY, min_size=2, max_size=8),
    mark=st.integers(0, 7),
    at=PLACE,
    kind=st.sampled_from(sorted(CONSISTENT_REWRITES)),
)
@DB
def test_a_consistent_rewrite_is_seen_through_a_covered_checkpoint(
    db: Database, tenant_a: SeedTenant, entries: list[dict[str, Any]], mark: int, at: int, kind: str
) -> None:
    """مهاجمی که همهٔ hashها را از نو حساب کرده یا انتها و سر را با هم عقب برده است."""
    assume(mark < len(entries))

    def check(conn: Conn) -> None:
        clean = read_chain(conn, tenant_a.id)
        [(marked, _)] = clean.checkpoints
        touched = clean.rows[at % len(clean.rows)].seq
        Tamper(kind, at=at).apply(conn, tenant_a.id)
        found = read_chain(conn, tenant_a.id)
        problems = found.problems()
        assert problems == sql_problems(conn, tenant_a.id)
        if found.rows and touched <= marked:
            assert [(p.seq, p.problem) for p in problems] == [(marked, "checkpoint_mismatch")]
        elif found.rows:
            assert problems == []  # این‌جا فقط لنگر بیرون از پایگاه داده کمک می‌کند

    in_rolled_back_chain(db, tenant_a, entries, {mark}, check)


# ---------------------------------------------------------------- بی پایگاه داده

TENANT = UUID("0a000000-0000-7000-8000-000000000001")
PURE_ROW = st.builds(
    AuditRow,
    tenant_id=st.just(TENANT),
    chain_no=st.just(0),
    seq=st.just(0),
    id=st.uuids(),
    occurred_at=MOMENT,
    recorded_at=MOMENT,
    actor_kind=st.just("system"),
    actor_user_id=st.none() | st.uuids(),
    act_staff_id=st.none(),
    impersonation_session_id=st.none(),
    session_id=st.none(),
    api_key_id=st.none(),
    device_id=st.none(),
    request_id=st.none() | TEXT,
    ip=st.none() | ADDRESS,
    user_agent=st.none() | TEXT,
    action=st.just("core.member.update"),
    resource_type=st.none() | TEXT,
    resource_id=st.none(),
    company_id=st.none(),
    branch_id=st.none(),
    outcome=st.just("success"),
    reason=st.none() | TEXT,
    details=DETAILS,
    details_sha256=st.just(b""),
    prev_hash=st.just(b""),
    row_hash=st.just(b""),
)


def sealed(rows: list[AuditRow]) -> list[AuditRow]:
    import hashlib

    chain: list[AuditRow] = []
    previous = genesis_hash(TENANT)
    for seq, row in enumerate(rows, start=1):
        digest = hashlib.sha256(row.details.encode()).digest()
        whole = replace(row, seq=seq, details_sha256=digest, prev_hash=previous)
        previous = row_hash(whole)
        chain.append(replace(whole, row_hash=previous))
    return chain


CHAIN = st.lists(PURE_ROW, min_size=1, max_size=8).map(sealed)


def head_of(chain: Sequence[AuditRow]) -> ChainHead:
    return ChainHead(chain[-1].seq, chain[-1].row_hash)


@pytest.mark.inv("INV-AUD-04")
@given(chain=CHAIN, data=st.data())
def test_reordered_deleted_duplicated_and_truncated_streams_are_seen(
    chain: list[AuditRow], data: st.DataObject
) -> None:
    """در فایل، ردیف‌ها هر ترتیبی می‌گیرند؛ جدول با کلید یکتایش این‌ها را نمی‌پذیرد."""
    assert verify_chain(chain, TENANT, head=head_of(chain)) == []
    place = st.integers(0, len(chain) - 1)
    broken = list(chain)
    match data.draw(st.sampled_from(["delete", "duplicate", "truncate", "shuffle", "append", "change"])):
        case "delete":
            del broken[data.draw(place)]
        case "duplicate":
            broken.insert(data.draw(st.integers(0, len(chain))), chain[data.draw(place)])
        case "truncate":
            broken = broken[: data.draw(place)]
        case "shuffle":
            broken = data.draw(st.permutations(chain))
        case "append":
            broken.append(replace(chain[data.draw(place)], seq=len(chain) + 1))
        case "change":
            index = data.draw(place)
            name = data.draw(st.sampled_from(["reason", "user_agent", "ip", "recorded_at", "details", "row_hash"]))
            broken[index] = replace(chain[index], **{name: data.draw(FIELDS[name])})
    found = verify_chain(broken, TENANT, head=head_of(chain))
    assert (found == []) == (broken == chain)


@pytest.mark.inv("INV-AUD-04")
@given(chain=CHAIN, at=st.integers(0, 7))
def test_a_row_of_another_tenant_is_not_part_of_the_chain(chain: list[AuditRow], at: int) -> None:
    index = at % len(chain)
    other = UUID(int=TENANT.int + 1)
    broken = [replace(r, tenant_id=other) if i == index else r for i, r in enumerate(chain)]
    assert "wrong_chain" in {p.problem for p in verify_chain(broken, TENANT, head=head_of(chain))}
    assert verify_chain(chain, other, head=head_of(chain)) != []


def export_of(chain: list[AuditRow], *, from_seq: int = 1) -> list[bytes]:
    now = datetime(2026, 11, 22, 8, 30, tzinfo=UTC)
    rows = [r for r in chain if r.seq >= from_seq]
    before = genesis_hash(TENANT) if from_seq == 1 else chain[from_seq - 2].row_hash
    return [
        export_header(TENANT, from_seq=from_seq, prev_hash=before, exported_at=now),
        *map(export_row, rows),
        export_footer(rows=len(rows), to_seq=None, head=head_of(chain), checkpoints=[], more=False),
    ]


@pytest.mark.inv("INV-AUD-04")
@given(chain=CHAIN, data=st.data())
def test_an_export_file_proves_itself_and_every_edit_of_a_row_shows(chain: list[AuditRow], data: st.DataObject) -> None:
    start = data.draw(st.integers(1, len(chain)))
    lines = export_of(chain, from_seq=start)
    verdict = verify_file(lines)
    assert (verdict.problems, verdict.rows, verdict.last_seq) == ((), len(chain) - start + 1, len(chain))
    index = data.draw(st.integers(1, len(lines) - 2))
    row = json.loads(lines[index])
    name = data.draw(st.sampled_from(["reason", "details", "canonical", "seq", "recorded_at", "prev_hash", "ip"]))
    values: dict[str, Any] = {
        "seq": row["seq"] + 1,
        "recorded_at": "2026-01-01T00:00:00.000001Z",
        "prev_hash": "00" * 32,
        "ip": "::ffff:10.0.0.1",
    }
    changed = row | {name: values.get(name, "{}  ")}
    assume(changed != row)
    edited = [*lines[:index], json.dumps(changed).encode(), *lines[index + 1 :]]
    assert verify_file(edited).problems != ()
    assert verify_file([*lines[:index], *lines[index + 1 :]]).problems != ()


@pytest.mark.db
@given(addresses=st.lists(ADDRESS, min_size=1, max_size=50))
@DB
def test_ip_text_is_the_host_text_of_postgres(db: Database, addresses: list[IPv4Address | IPv6Address]) -> None:
    fixed = [
        ip_address(a) for a in ("::", "::1", "1::", "::ffff:0:0", "::1.2.3.4", "1:0:0:2::", "::ffff:255.255.255.255")
    ]
    both = [*fixed, *addresses]
    with db.connect() as conn:
        found = conn.execute(
            "SELECT array_agg(host(a) ORDER BY n) FROM unnest(%s::inet[]) WITH ORDINALITY AS x(a, n)", (both,)
        ).fetchone()
    assert found == ([ip_text(a) for a in both],)


def test_the_canonical_text_is_length_prefixed() -> None:
    """بردار دستی: طول به نقطهٔ کد، NULL جدا از متن خالی، میکروثانیه پس از مبدأ."""
    row = AuditRow(
        tenant_id=TENANT, chain_no=0, seq=7, id=UUID(int=1),
        occurred_at=datetime(1969, 12, 31, 23, 59, 59, 999999, tzinfo=UTC),
        recorded_at=datetime(2026, 3, 20, 20, 30, 0, 1, tzinfo=UTC),
        actor_kind="system", actor_user_id=None, act_staff_id=None, impersonation_session_id=None, session_id=None,
        api_key_id=None, device_id=None, request_id="", ip=IPv6Address("::ffff:10.0.0.1"), user_agent="😀‌ب",
        action="a.b", resource_type=None, resource_id=None, company_id=None, branch_id=None, outcome="success",
        reason="1:x;", details="{}", details_sha256=bytes(32), prev_hash=bytes(32), row_hash=bytes(32),
    )  # fmt: skip
    assert canonical_text(row) == (
        "hkaudit1;36:0a000000-0000-7000-8000-000000000001;1:0;1:7;36:00000000-0000-0000-0000-000000000001;"
        "2:-1;16:1774038600000001;6:system;~;~;~;~;~;~;0:;15:::ffff:10.0.0.1;3:😀‌ب;3:a.b;~;~;~;~;7:success;4:1:x;;"
        f"64:{'0' * 64};"
    )


def test_a_gap_names_the_first_missing_row() -> None:
    rows = sealed([_plain(i) for i in range(5)])
    found = verify_chain([rows[0], rows[3], rows[4]], TENANT, head=head_of(rows))
    assert [(p.seq, p.problem) for p in found] == [(2, "gap"), (4, "prev_hash_mismatch")]
    assert [b.seq - a.seq for a, b in pairwise(rows)] == [1] * 4


def _plain(number: int) -> AuditRow:
    moment = datetime(2026, 1, 1, tzinfo=UTC)
    return AuditRow(
        TENANT, 0, 0, UUID(int=number), moment, moment, "system", None, None, None, None, None, None, None, None, None,
        "a.b", None, None, None, None, "success", None, "{}", b"", b"", b"",
    )  # fmt: skip


def test_the_stored_chain_helper_selects_a_window() -> None:
    rows = tuple(sealed([_plain(i) for i in range(4)]))
    chain = StoredChain(TENANT, rows, head_of(rows), ((3, rows[2].row_hash),))
    assert chain.problems() == chain.problems(2, 3) == chain.problems(3) == []
    assert [(p.seq, p.problem) for p in chain.problems(6)] == [(5, "missing_predecessor")]
