"""آداپتر پیامک (برنامهٔ فاز ۱ §S07): شکل درخواست، سه پایان ممکن، جایگزینی بی پیام تکراری و سنجش پیکربندی."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from tests.support.notifications import FakeProvider, provider_settings, sms_settings

from hesabketab.core.api import SmsOutcomeUnknownError, SmsRefusedError
from hesabketab.integrations.api.sms import FakeSmsSender, SmsConfigurationError, SmsSenders
from hesabketab.integrations.domain.sms.template import TemplateError, at_path, fill, fill_url
from hesabketab.integrations.infra.sms.failover import FailoverSmsSender
from hesabketab.kernel.modules import Plane, Role
from hesabketab.kernel.settings import DbSettings, SecretRef, Settings, SmsSettings

PHONE, CODE, KEY = "09120000001", "482913", "0199a000-0000-7000-8000-000000000001"
CREDENTIAL = "provider-credential-for-tests"
REPO = Path(__file__).resolve().parents[4]


@pytest.fixture
def base(monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("HK_T_SMS_CREDENTIAL", CREDENTIAL)
    monkeypatch.setenv("HK_T_UNUSED_DSN", "host=localhost")
    db = DbSettings(url_primary=SecretRef.parse("env://HK_T_UNUSED_DSN"))
    return Settings(deployment="test", plane=Plane.DATA, role=Role.API, db=db)


@pytest.fixture
async def first() -> AsyncIterator[FakeProvider]:
    async with FakeProvider().serving() as provider:
        yield provider


@pytest.fixture
async def second() -> AsyncIterator[FakeProvider]:
    async with FakeProvider().serving() as provider:
        yield provider


def chain(settings: Settings, first: FakeProvider, second: FakeProvider, **changes: Any) -> FailoverSmsSender:
    configured = sms_settings(
        settings, first=provider_settings(first, **changes), second=provider_settings(second, **changes)
    )
    (sender,) = SmsSenders()(configured)
    assert isinstance(sender, FailoverSmsSender)
    return sender


async def test_the_example_of_the_documentation_is_a_working_configuration(
    base: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    text = (REPO / "docs/adr/0015-rules-messaging-files.md").read_text(encoding="utf-8")
    example = text.partition("```toml\n")[2].partition("```")[0]
    config = tmp_path / "hesabketab.toml"
    config.write_text(example.replace("file:///etc/hesabketab/secrets/sms-first", "env://HK_T_SMS_CREDENTIAL"))
    monkeypatch.setenv("HK_CONFIG_FILE", str(config))
    settings = Settings(deployment="test", plane=Plane.DATA, role=Role.API, db=base.db)
    (sender,) = SmsSenders()(settings)
    assert isinstance(sender, FailoverSmsSender)


async def test_a_pattern_message_has_the_shape_of_the_settings(
    base: Settings, first: FakeProvider, second: FakeProvider
) -> None:
    result = await chain(base, first, second).send_pattern(PHONE, "otp", {"code": CODE}, KEY)
    assert (result.provider, result.message_id) == ("first", "7001")
    (heard,) = first.heard
    assert heard.path == "/pattern"
    assert heard.headers["x-api-key"] == CREDENTIAL
    assert heard.headers["x-message-key"] == KEY
    parameters = [{"name": "code", "value": CODE}]
    assert heard.body == {"mobile": PHONE, "templateId": "100001", "parameters": parameters}
    assert not second.heard


async def test_a_text_message_keeps_persian_and_never_expands_itself(
    base: Settings, first: FakeProvider, second: FakeProvider
) -> None:
    """متنی که خودش `{credential}` دارد راز سرویس‌دهنده را نمی‌گیرد."""
    text = "مانده ۱۲٬۵۰۰ ریال {credential}"
    await chain(base, first, second).send_text(PHONE, text, KEY)
    assert first.heard[0].body == {"receptor": [PHONE], "message": text, "line": "3000"}


async def test_a_form_provider_gets_flat_fields(base: Settings, first: FakeProvider, second: FakeProvider) -> None:
    body = {"receptor": "{to}", "template": "{pattern}", "token": "{param.code}"}
    sender = chain(base, first, second, encoding="form", pattern_body=body, text_body={"receptor": "{to}", "message": "{text}"})  # fmt: skip # noqa: E501
    await sender.send_pattern(PHONE, "otp", {"code": CODE}, KEY)
    assert first.heard[0].body == f"receptor={PHONE}&template=100001&token={CODE}"


@pytest.mark.parametrize("mood", ["refuse", "refuse_body", "unavailable"])
async def test_a_refusal_goes_to_the_next_provider_with_the_same_key(
    base: Settings, first: FakeProvider, second: FakeProvider, mood: str
) -> None:
    first.mood = mood
    result = await chain(base, first, second).send_pattern(PHONE, "otp", {"code": CODE}, KEY)
    assert result.provider == "second"
    assert second.deliveries == [KEY]
    assert first.deliveries == []


async def test_a_dead_address_goes_to_the_next_provider(base: Settings, second: FakeProvider) -> None:
    """هیچ بایتی نرفته است؛ استعلام لازم نیست."""
    async with FakeProvider().serving() as gone:
        port = gone.port
    result = await chain(base, FakeProvider(port=port), second, lookup=False).send_text(PHONE, "سلام", KEY)
    assert result.provider == "second"


@pytest.mark.parametrize("mood", ["silent", "error"])
async def test_a_silent_provider_that_has_the_message_ends_the_search(
    base: Settings, first: FakeProvider, second: FakeProvider, mood: str
) -> None:
    """پیام رفته و پاسخ گم شده است: استعلام می‌گوید رفته و نفر دوم نمی‌فرستد."""
    first.mood = mood
    result = await chain(base, first, second).send_pattern(PHONE, "otp", {"code": CODE}, KEY)
    assert (result.provider, result.message_id) == ("first", "7001")
    assert (first.deliveries, second.deliveries) == ([KEY], [])


UNREADABLE = {
    "empty": b"",
    "html": b"<html>OK</html>",
    "cut": b'{"return": {"status": 2',
    "too_large": b'{"pad": "' + b"x" * 200_000 + b'", "return": {"status": 200}}',
    "no_status": b'{"return": {}}',
    "null_status": b'{"return": {"status": null}}',
}


@pytest.mark.parametrize("raw", UNREADABLE.values(), ids=UNREADABLE)
async def test_an_unreadable_success_is_asked_and_never_sent_twice(
    base: Settings, first: FakeProvider, second: FakeProvider, raw: bytes
) -> None:
    """پاسخ ۲۰۰ که نتیجه‌اش خوانده نمی‌شود «نپذیرفتن» نیست: پیام شاید رفته باشد، پس نفر دوم بی استعلام نمی‌فرستد."""
    first.raw = raw
    result = await chain(base, first, second).send_pattern(PHONE, "otp", {"code": CODE}, KEY)
    assert (result.provider, result.message_id) == ("first", "7001")
    assert (first.deliveries, second.deliveries) == ([KEY], [])
    with pytest.raises(SmsOutcomeUnknownError):  # استعلام ندارد: همان‌جا می‌ایستد
        await chain(base, first, second, lookup=False).send_pattern(PHONE, "otp", {"code": CODE}, KEY)
    assert second.deliveries == []


async def test_a_lost_credential_file_goes_to_the_next_provider(
    base: Settings, first: FakeProvider, second: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """پروندهٔ راز سرویس‌دهندهٔ اول هنگام کار پاک شده است: هیچ درخواستی نرفته، پس نفر دوم می‌فرستد."""
    monkeypatch.setenv("HK_T_SMS_FIRST", CREDENTIAL)
    own = provider_settings(first, credential=SecretRef.parse("env://HK_T_SMS_FIRST"))
    (sender,) = SmsSenders()(sms_settings(base, first=own, second=provider_settings(second)))
    monkeypatch.delenv("HK_T_SMS_FIRST")
    result = await sender.send_pattern(PHONE, "otp", {"code": CODE}, KEY)
    assert result.provider == "second"
    assert first.heard == []
    assert isinstance(sender, FailoverSmsSender)
    with pytest.raises(SmsOutcomeUnknownError) as raised:
        await sender.find("another-key")
    assert not raised.value.final


async def test_a_timeout_without_the_message_fails_over_with_the_same_key(
    base: Settings, first: FakeProvider, second: FakeProvider
) -> None:
    first.mood = "lost"
    result = await chain(base, first, second).send_pattern(PHONE, "otp", {"code": CODE}, KEY)
    assert result.provider == "second"
    assert (first.deliveries, second.deliveries) == ([], [KEY])


@pytest.mark.parametrize(("lookup", "final"), [("broken", False), ("silent", False), ("none", True)])
async def test_an_unknown_outcome_is_never_sent_again(
    base: Settings, first: FakeProvider, second: FakeProvider, lookup: str, final: bool
) -> None:
    first.mood, first.lookup = "silent", lookup
    sender = chain(base, first, second, lookup=lookup != "none")
    with pytest.raises(SmsOutcomeUnknownError) as raised:
        await sender.send_pattern(PHONE, "otp", {"code": CODE}, KEY)
    assert raised.value.final is final
    assert (first.deliveries, second.deliveries) == ([KEY], [])


async def test_after_a_silence_the_next_message_starts_with_the_healthy_provider(
    base: Settings, first: FakeProvider, second: FakeProvider
) -> None:
    """کد تازه‌ای که کاربر دوباره می‌خواهد پشت همان سرویس‌دهندهٔ قطع نمی‌ماند؛ پس از دو دقیقه ترتیب تنظیمات برمی‌گردد."""
    now = 0.0
    sender = chain(base, first, second, lookup=False)
    sender._clock = lambda: now
    first.mood = "lost"
    with pytest.raises(SmsOutcomeUnknownError):
        await sender.send_pattern(PHONE, "otp", {"code": CODE}, KEY)
    assert (await sender.send_pattern(PHONE, "otp", {"code": "111111"}, "second-code")).provider == "second"
    first.mood, now = "ok", 121.0
    assert (await sender.send_pattern(PHONE, "otp", {"code": "222222"}, "third-code")).provider == "first"


async def test_the_same_key_is_sent_once(base: Settings, first: FakeProvider, second: FakeProvider) -> None:
    sender = chain(base, first, second)
    results = [await sender.send_text(PHONE, "سلام", KEY) for _ in range(3)]
    assert len(set(results)) == 1
    assert first.deliveries == [KEY]


async def test_find_asks_every_provider(base: Settings, first: FakeProvider, second: FakeProvider) -> None:
    sender = chain(base, first, second)
    assert await sender.find(KEY) is None
    second.accepted[KEY], second.deliveries = {}, [KEY]
    first.lookup = "broken"
    found = await sender.find(KEY)
    assert found is not None
    assert found.provider == "second"
    with pytest.raises(SmsOutcomeUnknownError):
        await sender.find("another-key")


async def test_all_refusing_is_a_refusal(base: Settings, first: FakeProvider, second: FakeProvider) -> None:
    first.mood = second.mood = "refuse"
    with pytest.raises(SmsRefusedError):
        await chain(base, first, second).send_text(PHONE, "سلام", KEY)


async def test_logs_and_errors_have_no_number_code_or_credential(
    base: Settings, first: FakeProvider, second: FakeProvider, capsys: Any, caplog: Any
) -> None:
    caplog.set_level(logging.DEBUG)
    first.mood = "silent"
    second.mood = "refuse"
    pattern = f"http://127.0.0.1:{first.port}/{{credential}}/send"
    sender = chain(base, first, second, pattern_url=pattern, lookup=False)
    with pytest.raises(SmsOutcomeUnknownError) as raised:
        await sender.send_pattern(PHONE, "otp", {"code": CODE}, KEY)
    output = capsys.readouterr()
    said = output.out + output.err + str(raised.value) + "".join(r.getMessage() for r in caplog.records if r.name.startswith("hesabketab"))  # fmt: skip # noqa: E501
    assert not [secret for secret in (PHONE, CODE, CREDENTIAL) if secret in said]
    assert first.heard[0].path == f"/{CREDENTIAL}/send"


# ---------------------------------------------------------------- پیکربندی


def real(settings: Settings) -> Settings:
    return settings.model_copy(update={"deployment": "onprem"})


def test_a_real_installation_without_a_provider_does_not_start(base: Settings) -> None:
    with pytest.raises(SmsConfigurationError, match="no SMS provider"):
        SmsSenders()(real(base))
    assert isinstance(SmsSenders()(base)[0], FakeSmsSender)


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"credential": SecretRef.parse("env://HK_T_ABSENT")}, "credential cannot be read"),
        ({"pattern_url": "https://elsewhere.example.ir/send"}, "pattern_url is not in egress_allowlist"),
        ({"patterns": {"otp": "1"}}, "no pattern code for invitation"),
        ({"pattern_body": {"mobile": "{to}", "x": "{text}"}}, "pattern_body uses unknown names: text"),
        ({"text_body": {"message": "{text}"}}, "text_body does not use {to}"),
        ({"encoding": "form"}, "pattern_body must be flat text"),
        ({"accepted_values": ()}, "accepted_path needs accepted_values"),
    ],
)
def test_a_wrong_provider_stops_the_start(base: Settings, change: dict[str, Any], problem: str) -> None:
    settings = sms_settings(real(base), kave=provider_settings(FakeProvider(port=1), **change))
    with pytest.raises(SmsConfigurationError, match=problem) as raised:
        SmsSenders()(settings)
    assert CREDENTIAL not in str(raised.value)


def test_the_order_names_every_provider() -> None:
    provider = provider_settings(FakeProvider(port=1))
    for order in ((), ("a", "a"), ("a", "b")):
        with pytest.raises(ValueError, match=r"sms\.order"):
            SmsSettings(providers={"a": provider}, order=order)


def test_provider_settings_come_from_the_toml_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """همان راهی که نصب واقعی پیکربندی می‌شود؛ راز با `file://` است و `env://` در نصب واقعی رد می‌شود."""
    file = tmp_path / "hesabketab.toml"
    text = """
deployment = "onprem"
role = "worker"
[db]
url_primary = "file:///run/secrets/dsn"
[sms]
order = ["kave"]
[sms.providers.kave]
credential = "%s"
pattern_url = "https://sms.example.ir/{credential}/verify/lookup.json"
pattern_body = {receptor = "{to}", template = "{pattern}", token = "{param.code}"}
patterns = {otp = "login", invitation = "invite"}
text_url = "https://sms.example.ir/{credential}/sms/send.json"
text_body = {receptor = "{to}", message = "{text}", localid = "{key}"}
encoding = "form"
"""
    monkeypatch.setenv("HK_CONFIG_FILE", str(file))
    file.write_text(text % "file:///run/secrets/sms")
    settings = Settings()
    assert settings.sms.providers["kave"].patterns["otp"] == "login"
    assert "sms.providers.kave.credential" in {where for where, _ in settings.secret_refs()}
    file.write_text(text % "env://SMS_CREDENTIAL")
    with pytest.raises(ValueError, match=r"sms\.providers\.kave\.credential uses env://"):
        Settings()


# ---------------------------------------------------------------- قالب


def test_templates_fill_names_once_and_refuse_unknown_ones() -> None:
    values, params = {"to": "{key}", "key": "k"}, {"code": "{to}", "name": "علی"}
    assert fill({"a": "{to}/{param.code}", "n": 3, "p": "{params}"}, values, params) == {
        "a": "{key}/{to}",
        "n": 3,
        "p": params,
    }
    assert fill_url("https://x/{key}", {"key": "a/b ?#"}) == "https://x/a%2Fb%20%3F%23"
    for template in ("{text}", "{param.absent}"):
        with pytest.raises(TemplateError):
            fill(template, values, params)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("a.0.id", "7"),
        ("a.1.id", None),
        ("a.x", None),
        ("ok", "true"),
        ("empty", None),
        ("zero", "0"),
        ("a", "[{'id': 7}]"),
    ],
)
def test_a_path_into_the_answer(path: str, value: str | None) -> None:
    document = {"a": [{"id": 7}], "ok": True, "empty": [], "zero": 0}
    assert at_path(document, path) == value
