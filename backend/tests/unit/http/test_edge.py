"""ترتیب و رفتار زنجیرهٔ لبه بی پایگاه داده (۰۱ §۵-۵): ترتیب، CORS، بدنه، پاسخ جریانی و قطع شدن کلاینت."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Mapping
from typing import Any, override
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI, Request
from starlette.responses import StreamingResponse
from starlette.types import Message, Receive, Scope, Send
from structlog.testing import capture_logs
from tests.support.http import FakeCredentials, SnapshotRouter

from hesabketab.kernel.context import Principal, TenantRef, TenantStatus, TxMode
from hesabketab.kernel.http.credentials import RequestContextSeed
from hesabketab.kernel.http.edge import _CredentialGuard, edge_middleware, is_tenantless
from hesabketab.kernel.http.problem import install_problem_handlers
from hesabketab.kernel.http.route import hk_route, policy_of
from hesabketab.kernel.http.settings import HttpSettings
from hesabketab.kernel.http.state import HttpRuntime
from hesabketab.kernel.modules import Plane
from hesabketab.kernel.ratelimit import LocalRateLimiter, RateClass, RateDecision, RateKey, RatePolicy

HOST = "shop.localhost"
TENANT = TenantRef(UUID(int=1), "shop", "local", TenantStatus.ACTIVE)
ORIGIN = "https://app.example"


class Trace(LocalRateLimiter):
    """ترتیب کارهای لایه‌ها را نگه می‌دارد."""

    def __init__(self, log: list[str]) -> None:
        super().__init__()
        self.log = log

    @override
    async def hit(self, key: RateKey, policy: RatePolicy) -> RateDecision:
        self.log.append(f"limit:{key.rate_class.value}")
        return await super().hit(key, policy)


class TracedRouter(SnapshotRouter):
    def __init__(self, log: list[str]) -> None:
        super().__init__({HOST: TENANT})
        self.log = log

    @override
    async def by_host(self, host: str) -> TenantRef | None:
        self.log.append("host")
        return await super().by_host(host)


class TracedCredentials(FakeCredentials):
    def __init__(self, log: list[str]) -> None:
        super().__init__()
        self.log = log

    @override
    async def resolve(self, *args: Any) -> Any:
        self.log.append("credential")
        return await super().resolve(*args)


def build(log: list[str], *, plane: Plane = Plane.DATA, **settings: Any) -> FastAPI:
    http = HttpSettings(**settings)
    app = FastAPI(middleware=edge_middleware(http, plane))
    install_problem_handlers(app)
    app.state.hk_http = HttpRuntime(
        plane=plane,
        settings=http,
        limiter=Trace(log),
        policies=http.policies(),
        tenant_router=TracedRouter(log),
        credential_resolver=TracedCredentials(log),
        cursor_key=b"k" * 32,
        digest_key=b"d" * 32,
    )

    @app.post("/api/v1/core/echo")
    async def echo(request: Request) -> dict[str, int]:
        return {"bytes": len(await request.body())}

    @app.post("/api/v1/auth/login")
    async def login() -> dict[str, bool]:
        log.append("handler")
        return {"ok": True}

    @app.get("/api/v1/core/stream")
    async def stream() -> StreamingResponse:
        async def parts() -> AsyncIterator[bytes]:
            for i in range(3):
                log.append(f"part:{i}")
                yield b"x"

        return StreamingResponse(parts(), media_type="text/event-stream")

    return app


def client(app: FastAPI, host: str = HOST, **options: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=f"https://{host}", **options)


# ---------------------------------------------------------------- ترتیب


async def test_edge_order() -> None:
    names = [getattr(m.cls, "__name__", "") for m in edge_middleware(HttpSettings(cors_origins=(ORIGIN,)), Plane.DATA)]
    assert names == [
        "RequestContextMiddleware",
        "ResponseHeadersMiddleware",
        "CORSMiddleware",
        "UnhandledErrorMiddleware",
        "BodyLimitMiddleware",
        "PreAuthRateLimitMiddleware",
        "AuthenticationMiddleware",
        "TenantResolutionMiddleware",
        "ClientCompatibilityMiddleware",
    ]
    log: list[str] = []
    app = build(log)
    async with client(app) as api:
        sign_in(app, api, 1)
        await api.post("/api/v1/auth/login")
        assert log == ["limit:auth.login", "limit:auth.login", "host", "credential", "handler"]


async def test_a_refusal_stops_everything_behind_it() -> None:
    log: list[str] = []
    app = build(log, rate_limits={"auth.login": ((1, 60),)}, min_client_versions={"web": "2027.1"})
    async with client(app, headers={"Authorization": "Bearer x"}) as api:
        assert (await api.post("/api/v1/auth/login")).status_code == 200
        del log[:]
        assert (await api.post("/api/v1/auth/login")).status_code == 429
        assert log == ["limit:auth.login"]
        del log[:]
        old = await api.post("/api/v1/core/echo", headers={"X-HK-Client": "web/2026.1"})
        # رد لبه را هیچ سقف مسیری نشمرده است؛ خود لبه می‌شمارد
        assert (old.status_code, log) == (426, ["host", "credential", "limit:credential_failed", "limit:read"])
        # فروش آفلاین صندوق کهنه هم باید برسد
        push = await api.post("/api/v1/pos/sync/push", headers={"X-HK-Client": "web/2026.1"})
        assert push.status_code == 404
    async with client(app, host="nobody.localhost", headers={"Authorization": "Bearer x"}) as stranger:
        del log[:]
        assert (await stranger.post("/api/v1/core/echo")).status_code == 404
        assert log == ["host", "limit:unknown_host"]


def test_paths_without_a_tenant() -> None:
    for path in (
        "/healthz", "/readyz", "/api/v1/system/health/live", "/api/v1/system/health/ready", "/api/v1/meta/errors",
        "/api/v1/meta/errors/core.auth.forbidden", "/api/v1/meta/client-compat", "/api/v1/meta/openapi.json",
    ):  # fmt: skip
        assert is_tenantless(path)
    for path in (
        "/", "/healthz/", "/api/v1/meta/client-config", "/api/v1/meta/event-types", "/api/v1/meta/errors/a/b",
        "/api/v1/system/version", "/api/v1/core/jobs", "/healthz\n",
    ):  # fmt: skip
        assert not is_tenantless(path)


async def test_the_control_plane_has_no_tenant() -> None:
    log: list[str] = []
    async with client(build(log, plane=Plane.CONTROL), host="console.example") as api:
        assert (await api.post("/api/v1/core/echo", content=b"abc")).json() == {"bytes": 3}
    assert log == ["limit:read"]


def sign_in(app: FastAPI, api: httpx.AsyncClient, user: int) -> None:
    seed = RequestContextSeed(principal=Principal(kind="user", user_id=UUID(int=user)), tenant_id=TENANT.tenant_id)
    api.headers["Authorization"] = f"Bearer {app.state.hk_http.credential_resolver.issue(seed)}"


async def test_authenticated_auth_routes_do_not_spend_the_login_quota() -> None:
    """همهٔ صندوق‌های یک فروشگاه یک IP دارند: کار کاربر واردشده سقف ورود همکارانش را مصرف نمی‌کند."""
    log: list[str] = []
    app = build(log)
    async with client(app) as api:
        sign_in(app, api, 1)
        for path in ("logout", "logout-all", "switch-tenant", "totp/confirm", "pin-login"):
            await api.post(f"/api/v1/auth/{path}")
        await api.get("/api/v1/auth/session")
        assert "limit:auth.login" not in log
        await api.post("/api/v1/auth/otp/send")
        await api.post("/api/v1/auth/logout/")
        assert log.count("limit:auth.login") == 4


@pytest.mark.parametrize("path", ["pin-login", "password/change", "totp", "totp/confirm", "recovery-codes"])
async def test_a_signed_in_user_cannot_guess_without_a_limit(path: str) -> None:
    """نشست دزدیده‌شده نباید PIN یا کد شش‌رقمی را بی‌کران حدس بزند؛ سقف هر کاربر مستقل از IP اوست."""
    log: list[str] = []
    app = build(log)
    async with client(app) as api, client(app) as colleague, client(app) as anonymous:
        sign_in(app, api, 1)
        sign_in(app, colleague, 2)
        answers = [(await api.post(f"/api/v1/auth/{path}")).status_code for _ in range(12)]
        assert answers == [404] * 10 + [429] * 2
        assert (await colleague.post(f"/api/v1/auth/{path}")).status_code == 404
        del log[:]
        await anonymous.post(f"/api/v1/auth/{path}")
        assert log == ["host", "limit:auth.login", "limit:auth.login"]


# ---------------------------------------------------------------- گواهی نادرست و پاسخ ناشمرده


async def test_wrong_credentials_are_limited_and_known_good_ones_still_pass() -> None:
    log: list[str] = []
    app = build(log, rate_limits={"credential_failed": ((3, 60),)})
    async with client(app) as api, client(app, headers={"Authorization": "Bearer old"}) as stale:
        sign_in(app, api, 1)
        assert (await api.post("/api/v1/core/echo")).status_code == 200
        assert [(await stale.post("/api/v1/core/echo")).status_code for _ in range(4)] == [200, 200, 200, 429]
        del log[:]
        refused = await stale.post("/api/v1/core/echo")
        assert (refused.status_code, log) == (429, ["host", "limit:read"])  # هیچ جست‌وجویی در پایگاه داده نشد
        assert 1 <= int(refused.headers["retry-after"]) <= 60
        # همان IP (یک NAT): گواهی‌ای که پیش‌تر درست بوده است بیرون نمی‌ماند
        assert (await api.post("/api/v1/core/echo")).status_code == 200


def test_the_credential_guard_forgets() -> None:
    now = [0.0]
    guard = _CredentialGuard(clock=lambda: now[0])
    guard.block("ip:1", 30)
    assert (guard.wait("ip:1", "a"), guard.wait("ip:2", "a")) == (31, 0)
    guard.accept("a")
    assert (guard.wait("ip:1", "a"), guard.wait("ip:1", "b")) == (0, 31)
    guard.reject("a")
    assert guard.wait("ip:1", "a") == 31
    now[0] = 30.0
    assert guard.wait("ip:1", "a") == 0
    for number in range(guard._MAX_ENTRIES + 5):
        guard.block(f"ip:{number}", 10)
        guard.accept(str(number))
    assert (len(guard._blocked), len(guard._known)) == (guard._MAX_ENTRIES, guard._MAX_ENTRIES)


async def test_an_answer_that_no_limit_counted_is_counted_by_the_edge() -> None:
    """مسیر ناشناخته، روش نادرست و رد لبه هم کار می‌برند؛ پویش مسیرها بی‌سقف نیست."""
    log: list[str] = []
    app = build(log, rate_limits={"read": ((3, 60),)})
    async with client(app) as api:
        answers = [
            await api.get("/api/v1/core/nothing"),
            await api.get("/wp-login.php"),
            await api.delete("/api/v1/core/echo"),
            await api.get("/api/v1/core/nothing"),
        ]
        assert [a.status_code for a in answers] == [404, 404, 405, 429]
        assert log.count("limit:read") == 4
        assert answers[0].headers["ratelimit"] == '"read";r=2;t=20'
        assert answers[3].json()["code"] == "core.rate_limit.exceeded"
        assert int(answers[3].headers["retry-after"]) >= 1


# ---------------------------------------------------------------- CORS


async def test_no_other_origin_by_default() -> None:
    async with client(build([]), headers={"Origin": ORIGIN}) as api:
        response = await api.post("/api/v1/core/echo")
        assert not [h for h in response.headers if h.startswith("access-control")]


async def test_a_listed_origin_never_gets_credentials() -> None:
    app = build([], cors_origins=(ORIGIN,))
    preflight = {
        "Origin": ORIGIN,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization,idempotency-key,if-match",
    }
    async with client(app) as api:
        allowed = await api.options("/api/v1/core/echo", headers=preflight)
        assert (allowed.status_code, allowed.headers["access-control-allow-origin"]) == (200, ORIGIN)
        assert "access-control-allow-credentials" not in allowed.headers
        other = await api.options("/api/v1/core/echo", headers=preflight | {"Origin": "https://evil.example"})
        assert "access-control-allow-origin" not in other.headers
        cookie = await api.options(
            "/api/v1/core/echo", headers=preflight | {"Access-Control-Request-Headers": "x-hk-csrf"}
        )
        assert cookie.status_code == 400
        actual = await api.post("/api/v1/core/echo", headers={"Origin": ORIGIN})
        assert "Idempotent-Replayed" in actual.headers["access-control-expose-headers"]
        # خطا هم سرآیند CORS دارد تا کلاینت کد آن را بخواند
        refused = await api.post("/api/v1/core/echo", content=b"x" * 3_000_000, headers={"Origin": ORIGIN})
        assert (refused.status_code, refused.headers["access-control-allow-origin"]) == (413, ORIGIN)


# ---------------------------------------------------------------- بدنه


async def chunks(size: int, count: int) -> AsyncIterator[bytes]:
    for _ in range(count):
        yield b"x" * size


async def _handler() -> None: ...


@pytest.mark.parametrize(
    ("policy", "limit"),
    [
        (None, 2),
        ({}, 2),
        ({"rate_class": RateClass.BULK}, 5),
        ({"raw_body": 8 * 1024 * 1024}, 8),
    ],
)
async def test_the_limit_is_the_one_of_the_route(policy: dict[str, Any] | None, limit: int) -> None:
    app = build([])
    path = "/api/v1/core/read"

    async def read(request: Request) -> dict[str, int]:
        return {"bytes": len(await request.body())}

    if policy is not None:
        declared = policy_of(hk_route(permission=None, tx=TxMode.WRITE, **policy)(_handler))
        read.__hk_route__ = declared  # type: ignore[attr-defined]
    app.add_api_route(path, read, methods=["POST"])
    size = limit * 1024 * 1024
    async with client(app) as api:
        sign_in(app, api, 1)
        assert (await api.post(path, content=b"x" * size)).json() == {"bytes": size}
        assert (await api.post(path, content=chunks(size // 4, 4))).json() == {"bytes": size}
        for body in (b"x" * (size + 1), chunks(size // 4 + 1, 4)):
            refused = await api.post(path, content=body)
            assert (refused.status_code, refused.json()["code"]) == (413, "core.request.too_large")
            assert refused.json()["params"] == {"limit_bytes": size}
            assert refused.headers["x-content-type-options"] == "nosniff"


async def test_an_anonymous_body_is_never_read() -> None:
    """۴۰۱ پیش از خواندن بدنه: وگرنه هر ناشناس تا سقف مسیر حافظه و پهنای باند ما را می‌گیرد."""
    app = build([])

    @app.post("/api/v1/core/private")
    async def private(body: dict[str, Any]) -> None: ...

    private.__hk_route__ = policy_of(hk_route(permission="p", tx=TxMode.WRITE)(_handler))  # type: ignore[attr-defined]
    sent = [{"type": "http.request", "body": b"[1", "more_body": True} for _ in range(3)]
    status, body = await _call(app, {"content-type": "application/json"}, sent, path="/api/v1/core/private")
    assert (status, json.loads(body)["code"], len(sent)) == (401, "core.auth.unauthenticated", 3)


@pytest.mark.parametrize("declared", ["3000000", "9" * 5000])
async def test_a_declared_length_over_the_limit_is_refused_before_reading(declared: str) -> None:
    sent = [{"type": "http.request", "body": b"x", "more_body": True}]
    status, body = await _call(build([]), {"content-length": declared}, sent)
    assert (status, json.loads(body)["code"], len(sent)) == (413, "core.request.too_large", 1)


async def test_the_size_of_the_headers_is_limited() -> None:
    """زنجیرهٔ بلند XFF یا کوکی پیش از هر سقف دیگری خوانده می‌شود؛ پس حجمش خودش سقف دارد."""
    log: list[str] = []
    async with client(build(log)) as api:
        fine = await api.post("/api/v1/core/echo", headers={"Cookie": "a=" + "b" * 30_000})
        assert fine.status_code == 200
        del log[:]
        refused = await api.post("/api/v1/core/echo", headers={"X-Forwarded-For": "10.0.0.1," * 4000})
        assert (refused.status_code, refused.json()["code"], log) == (413, "core.request.too_large", [])
        assert refused.json()["params"] == {"limit_bytes": 32 * 1024}
        assert refused.headers["x-content-type-options"] == "nosniff"


async def test_an_ignored_forwarded_header_is_reported_once() -> None:
    """پراکسی‌ای که در پیکربندی نیست همهٔ کاربران را یک IP نشان می‌دهد؛ این خطا نباید بی‌صدا بماند."""
    async with client(build([], trusted_proxies=("10.0.0.0/8",))) as api:
        with capture_logs() as logs:
            for _ in range(3):
                await api.post("/api/v1/core/echo", headers={"X-Forwarded-For": "203.0.113.7"})
    warned = [entry for entry in logs if entry["event"] == "forwarded_header_ignored"]
    assert [(entry["log_level"], entry["setting"]) for entry in warned] == [("warning", "HK_HTTP__TRUSTED_PROXIES")]
    async with client(build([])) as api:  # همین میزبان معتبر است
        with capture_logs() as logs:
            await api.post("/api/v1/core/echo", headers={"X-Forwarded-For": "203.0.113.7"})
    assert not [entry for entry in logs if entry["event"] == "forwarded_header_ignored"]


async def test_a_lying_length_is_counted_too() -> None:
    sent = [{"type": "http.request", "body": b"x" * 1_100_000, "more_body": True} for _ in range(5)]
    status, body = await _call(build([]), {"content-length": "10"}, sent)
    assert (status, json.loads(body)["code"]) == (413, "core.request.too_large")
    assert len(sent) == 3  # پس از ۲ مگابایت دیگر خوانده نمی‌شود


async def _call(
    app: FastAPI, headers: Mapping[str, str], messages: list[dict[str, Any]], *, path: str = "/api/v1/core/echo"
) -> tuple[int, bytes]:
    scope: Scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "https",
        "path": path, "raw_path": path.encode(), "query_string": b"",
        "headers": [(b"host", HOST.encode()), *((k.encode(), v.encode()) for k, v in headers.items())],
        "client": ("127.0.0.1", 1), "server": (HOST, 443),
    }  # fmt: skip
    answer: list[Message] = []

    async def receive() -> Message:
        return messages.pop(0) if messages else {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        answer.append(message)

    await app(scope, receive, send)
    return answer[0]["status"], b"".join(m.get("body", b"") for m in answer[1:])


# ---------------------------------------------------------------- پاسخ جریانی


async def test_a_stream_is_not_buffered() -> None:
    log: list[str] = []
    app = build(log)

    async def receive() -> Message:
        await asyncio.Event().wait()
        raise AssertionError

    async def send(message: Message) -> None:
        if message["type"] == "http.response.body" and message.get("body"):
            log.append("sent")

    scope: Scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"}, "http_version": "1.1", "method": "GET",
        "scheme": "https", "path": "/api/v1/core/stream", "raw_path": b"/api/v1/core/stream", "query_string": b"",
        "headers": [(b"host", HOST.encode())], "client": ("127.0.0.1", 1), "server": (HOST, 443),
    }  # fmt: skip
    await app(scope, receive, send)
    assert log == ["host", "limit:read", "part:0", "sent", "part:1", "sent", "part:2", "sent"]


async def test_other_protocols_pass_through() -> None:
    seen: list[str] = []

    async def inner(scope: Scope, receive: Receive, send: Send) -> None:
        seen.append(scope["type"])

    for middleware in reversed(edge_middleware(HttpSettings(), Plane.DATA)):
        inner = middleware.cls(inner, *middleware.args, **middleware.kwargs)  # type: ignore[assignment]

    async def receive() -> Message:
        raise AssertionError

    async def send(message: Message) -> None:
        raise AssertionError

    await inner({"type": "websocket"}, receive, send)
    assert seen == ["websocket"]
