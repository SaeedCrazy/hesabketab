"""دستگاه صندوق در آزمون: کلید، ثبت، توکن دستگاه و ورود با PIN."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from uuid import UUID, uuid4

import httpx
from cryptography.hazmat.primitives.asymmetric.ec import ECDSA, SECP256R1, EllipticCurvePrivateKey
from cryptography.hazmat.primitives.asymmetric.ec import generate_private_key as new_p256
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from tests.support.identity import Browser, IdentityApp, NativeApp, Person
from tests.support.tenants import SeedTenant

CASHIER = {"core.device.manage", "pos.session.open", "core.member.read"}
PIN = "4826"


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class DeviceKey:
    """کلید دستگاه؛ همان کاری که اپ صندوق یا WebCrypto می‌کند."""

    def __init__(self, alg: str = "ed25519") -> None:
        self.alg = alg
        self._signer: Ed25519PrivateKey | EllipticCurvePrivateKey = (
            Ed25519PrivateKey.generate() if alg == "ed25519" else new_p256(SECP256R1())
        )

    @property
    def public(self) -> str:
        key = self._signer.public_key()
        if isinstance(self._signer, Ed25519PrivateKey):
            return b64(key.public_bytes(Encoding.Raw, PublicFormat.Raw))
        return b64(key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint))

    def sign(self, challenge: str, *, webcrypto: bool = True, prefix: str = "hk-device-login-v1:") -> str:
        message = f"{prefix}{challenge}".encode()
        if isinstance(self._signer, Ed25519PrivateKey):
            return b64(self._signer.sign(message))
        der = self._signer.sign(message, ECDSA(SHA256()))
        if not webcrypto:
            return b64(der)
        r, s = decode_dss_signature(der)
        return b64(r.to_bytes(32) + s.to_bytes(32))


@dataclass
class Till:
    id: str
    key: DeviceKey
    client: NativeApp


async def register(browser: Browser, tenant: SeedTenant, **more: object) -> httpx.Response:
    body = {
        "company_id": str(tenant.company_id),
        "branch_id": str(tenant.branch_id),
        "kind": "pos",
        "name": "صندوق ۱",
        **more,
    }
    return await browser.post("/core/devices", body, headers={"Idempotency-Key": str(uuid4())})


def enrolment(code: str, key: DeviceKey) -> dict[str, str]:
    return {"enrollment_code": code, "key_alg": key.alg, "public_key": key.public, "app_version": "2027.1.0"}


async def token_for(client: NativeApp, device_id: str, key: DeviceKey) -> httpx.Response:
    challenge = (await client.post("/auth/device/challenge", {"device_id": device_id})).json()["challenge"]
    return await client.post("/auth/device/token", {"challenge": challenge, "signature": key.sign(challenge)})


async def working_till(app: IdentityApp, browser: Browser, tenant: SeedTenant, alg: str = "ed25519") -> Till:
    """دستگاه ثبت و فعال‌شده با توکن دستگاه در دست."""
    created = (await register(browser, tenant)).json()
    key, client = DeviceKey(alg), await app.native(tenant.ref, "pos")
    enrolled = await client.post(f"/core/devices/{created['id']}/enroll", enrolment(created["enrollment_code"], key))
    assert enrolled.status_code == 200, enrolled.text
    issued = await token_for(client, created["id"], key)
    assert issued.status_code == 200, issued.text
    client.token = issued.json()["device_token"]
    return Till(created["id"], key, client)


async def set_pin(browser: Browser, who: Person, pin: str = PIN) -> httpx.Response:
    return await browser.call("PUT", f"/core/members/{who.membership_id}/pin", {"pin": pin})


async def pin_login(till: Till, membership_id: UUID, pin: str = PIN) -> httpx.Response:
    return await till.client.post("/auth/pin-login", {"membership_id": str(membership_id), "pin": pin})


def seat(app: IdentityApp, till: Till, response: httpx.Response) -> NativeApp:
    """کلاینت صندوق با نشستی که PIN باز کرده است."""
    assert response.status_code == 200, response.text
    client = NativeApp(till.client.http, till.client.host, "pos")
    client.token = response.json()["access_token"]
    return client
