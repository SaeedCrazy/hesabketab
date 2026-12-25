"""قرارداد OpenAPI (۰۱ §۵-۲۲-۴): سیاست هر مسیر از همان `hk_route` در سند می‌آید، نه از دست‌نوشته.

کلاینت TypeScript از `x-hk-idempotency` می‌فهمد کدام عملیات کلید می‌خواهد و oasdiff تغییر ناسازگار را می‌گیرد (INV-API-09).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from fastapi import FastAPI
from fastapi.routing import APIRoute

from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.etag import ETAG_RE
from hesabketab.kernel.http.headers import CSRF_COOKIE, SESSION_COOKIE
from hesabketab.kernel.http.idempotency import IDEMPOTENCY_KEY_RE, REPLAYED_HEADER
from hesabketab.kernel.http.problem import PROBLEM_MEDIA_TYPE, Problem
from hesabketab.kernel.http.route import DATA_AS_OF_HEADER, Idem, RoutePolicy, policy_of

__all__ = ["api_routes", "install_openapi"]

_SECURITY_SCHEMES = {
    "session": {
        "type": "apiKey",
        "in": "cookie",
        "name": SESSION_COOKIE,
        "description": f"Browser session. Unsafe methods also send X-HK-CSRF with the value of {CSRF_COOKIE}.",
    },
    "token": {"type": "http", "scheme": "bearer", "description": "API key, device token or impersonation token."},
}
_PROBLEM_RESPONSE = {
    "description": "Problem (RFC 9457)",
    "content": {PROBLEM_MEDIA_TYPE: {"schema": {"$ref": "#/components/schemas/Problem"}}},
}


def api_routes(app: FastAPI) -> Iterator[tuple[APIRoute, RoutePolicy | None]]:
    """مسیرهای محصول (آنچه در قرارداد می‌آید)، هرکدام با سیاستش."""
    for route in app.routes:
        if isinstance(route, APIRoute) and route.include_in_schema:
            yield route, policy_of(route.endpoint)


def install_openapi(app: FastAPI) -> None:
    generate = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            document = generate()
            _describe(app, document)
            app.openapi_schema = document
        return app.openapi_schema

    app.openapi = openapi  # type: ignore[method-assign]


def _describe(app: FastAPI, document: dict[str, Any]) -> None:
    components = document.setdefault("components", {})
    schemas = components.setdefault("schemas", {})
    problem = Problem.model_json_schema(ref_template="#/components/schemas/{model}", mode="serialization")
    for name, schema in problem.pop("$defs", {}).items():
        schemas.setdefault(name, schema)
    schemas["Problem"] = problem
    for unused in ("HTTPValidationError", "ValidationError"):  # FastAPI ۴۲۲ خودش را می‌نویسد؛ پاسخ واقعی Problem است
        schemas.pop(unused, None)
    components["schemas"] = dict(sorted(schemas.items()))
    components["securitySchemes"] = _SECURITY_SCHEMES
    for route, policy in api_routes(app):
        for method in route.methods:
            _describe_operation(document["paths"][route.path_format][method.lower()], route, policy)


def _describe_operation(operation: dict[str, Any], route: APIRoute, policy: RoutePolicy | None) -> None:
    operation["tags"] = [route.unique_id.split("_", 1)[0]]
    responses: dict[str, Any] = operation["responses"]
    responses.pop("422", None)
    responses["default"] = _PROBLEM_RESPONSE
    if policy is None:
        return
    if policy.raw_body is not None:
        operation["x-hk-max-body-bytes"] = policy.raw_body
        binary = {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}
        operation.setdefault("requestBody", {"required": True, "content": binary})
    keyed = policy.keyed and route.methods != {"GET"}
    operation["x-hk-permission"] = policy.permission
    operation["x-hk-idempotency"] = policy.idempotency.value if keyed else "none"
    operation["x-hk-money-moving"] = policy.money_moving
    operation["x-hk-rate-class"] = policy.rate_class.value
    operation["security"] = [] if policy.public else [{name: []} for name in _SECURITY_SCHEMES]
    success = next(value for status, value in responses.items() if status.startswith("2"))
    headers: dict[str, Any] = success.setdefault("headers", {}) if keyed or policy.tx is TxMode.REPORT else {}
    parameters = operation.get("parameters", [])
    first_value = any(parameter["name"] == "If-None-Match" for parameter in parameters)  # یکی از دو سرآیند لازم است
    for parameter in parameters:
        if parameter["name"] == "If-Match":  # امضای Python نبودش را می‌پذیرد تا پاسخ ۴۲۸ باشد، نه ۴۲۲
            pattern = {"type": "string", "pattern": f"^{ETAG_RE.pattern}$"}
            parameter.update(required=not first_value, schema=pattern)
    if keyed:
        operation.setdefault("parameters", []).append(
            {
                "name": "Idempotency-Key",
                "in": "header",
                "required": policy.idempotency is Idem.REQUIRED,
                "schema": {"type": "string", "pattern": f"^{IDEMPOTENCY_KEY_RE.pattern}$"},
            }
        )
        headers[REPLAYED_HEADER] = {
            "description": "Present when the stored response of an earlier identical request is replayed.",
            "schema": {"type": "string"},
        }
    if policy.tx is TxMode.REPORT:
        headers[DATA_AS_OF_HEADER] = {
            "description": "The data of this report is complete up to this time.",
            "schema": {"type": "string", "format": "date-time"},
        }
