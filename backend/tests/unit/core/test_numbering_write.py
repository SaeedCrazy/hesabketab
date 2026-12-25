"""شماره و سند در یک دستور (`NumberedWrite`): قفل شمارنده یک رفت‌وبرگشت کوتاه‌تر می‌ماند (ADR 0020 §۸)."""

from __future__ import annotations

from types import NoneType
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import BigInteger, Text, Uuid
from sqlalchemy.types import TypeEngine

from hesabketab.core.api import NumberedWrite
from hesabketab.kernel.db.fn import DbFn

NUMBER: dict[str, TypeEngine[Any]] = {
    "p_reference_no": BigInteger(),
    "p_reference_text": Text(),
    "p_number_issued_id": Uuid(),
}
WRITE_INVOICE = DbFn("sales.write_invoice", {"p_header": Text(), **NUMBER}, returns=NoneType)


def test_the_document_gets_the_number_of_the_same_statement() -> None:
    write = NumberedWrite(WRITE_INVOICE, {"p_header": "{}"})
    assert " ".join(str(write.statement).split()) == (
        "SELECT n.number_id, n.value, n.formatted, sales.write_invoice(p_reference_no => n.value,"
        " p_reference_text => n.formatted, p_number_issued_id => n.number_id, p_header => :p_header)"
        " FROM core.number_next(p_series_id => :n_p_series_id, p_period_key => :n_p_period_key,"
        " p_template => :n_p_template, p_doc_type => :n_p_doc_type, p_doc_id => :n_p_doc_id) AS n"
    )


@pytest.mark.parametrize(
    ("fn", "params"),
    [
        (WRITE_INVOICE, {}),
        (WRITE_INVOICE, {"p_header": "{}", "p_lines": "[]"}),
        (WRITE_INVOICE, {"p_header": "{}", "p_reference_no": 7}),  # شماره را فقط شمارنده می‌دهد
        (DbFn("sales.unnumbered", {"p_header": Text()}, returns=UUID), {"p_header": "{}"}),
    ],
)
def test_a_wrong_set_of_arguments_is_a_code_error(fn: DbFn[object], params: dict[str, object]) -> None:
    with pytest.raises(TypeError, match="takes the number and exactly"):
        NumberedWrite(fn, params)
