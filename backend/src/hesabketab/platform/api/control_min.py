"""صفحهٔ کنترل حداقلی (برنامهٔ فاز ۱ §S08): ساختن و امضای سندهایی که سلول می‌خواند. پایگاه داده ندارد (ADR 0018)."""

from __future__ import annotations

from hesabketab.contracts.control.v1 import ControlBody, SignedDoc
from hesabketab.kernel.security.signing import SigningPurpose
from hesabketab.platform.domain.control_min import (
    ControlDocumentError,
    DesiredStateBuilder,
    RoutingSnapshotBuilder,
    StateChange,
    TenantIdentity,
)
from hesabketab.platform.infra.control_folder import ControlFolder
from hesabketab.platform.infra.keychain import DevelopmentChain, development_chain, keyring_entry
from hesabketab.platform.infra.signing import DocumentSigner, KeyedDocumentSigner, body_bytes

__all__ = [
    "ControlDocumentError",
    "ControlFolder",
    "DesiredStateBuilder",
    "DevelopmentChain",
    "DocumentSigner",
    "KeyedDocumentSigner",
    "RoutingSnapshotBuilder",
    "StateChange",
    "TenantIdentity",
    "development_chain",
    "keyring_entry",
    "sign_document",
]


def sign_document(signer: DocumentSigner, document: ControlBody) -> SignedDoc:
    return signer.sign(body_bytes(document), SigningPurpose.CONTROL)
