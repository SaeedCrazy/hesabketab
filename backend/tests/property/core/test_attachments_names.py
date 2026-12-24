"""نام و محتوای دلخواه: نام پاک‌شده همیشه از CHECK پایگاه داده می‌گذرد و سنجنده هرگز نمی‌شکند."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from hesabketab.core.domain.attachments import ContentInspector, FileRefusedError, clean_file_name
from hesabketab.kernel.text.normalize import fa_normalize_text

_HOSTILE = st.sampled_from([*'/\\:*?"<>|.%\r\n\x00\u202e\u200b\u200c／℀⁄‥…کيك', "../", "NUL", "con.", ".pdf"])
NAMES = st.one_of(st.text(max_size=400), st.lists(_HOSTILE, max_size=40).map("".join))


@given(NAMES)
def test_a_cleaned_name_always_fits_its_column(raw: str) -> None:
    name = clean_file_name(raw)
    assert 1 <= len(name) <= 255
    assert not set(name) & set('/\\\x00\r\n"\u202e')
    assert name == name.strip(" .")
    assert fa_normalize_text(name) == name
    assert clean_file_name(name) == name


@given(
    st.binary(max_size=3000), st.sampled_from([b"", b"PK\x03\x04", b"%PDF-", b"\xff\xfe", b"RIFF"]), st.integers(1, 700)
)
def test_no_content_breaks_the_inspector(body: bytes, start: bytes, step: int) -> None:
    whole = start + body
    outcomes: list[str] = []
    for size in (step, len(whole) or 1):
        inspector = ContentInspector()
        try:
            for at in range(0, len(whole), size):
                inspector.feed(whole[at : at + size])
            outcomes.append(inspector.finish().content_type)
        except FileRefusedError as exc:
            outcomes.append(exc.reason)
    assert outcomes[0] == outcomes[1]  # نتیجه به مرز تکه‌ها بسته نیست
