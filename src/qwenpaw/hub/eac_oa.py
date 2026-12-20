"""Proof-bound EAC approval requests and their Hub representations."""

import base64
import hashlib
import json
import time
from typing import Annotated, Any
from uuid import uuid4

import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from pydantic import AwareDatetime, BaseModel, Field, StringConstraints

EAC_OA_SUBMIT = "submit_oa_processing"
EAC_OA_STATUS = "get_oa_processing_status"
EAC_OA_APPROVAL_TOOLS = frozenset({EAC_OA_SUBMIT, EAC_OA_STATUS})

EACInvocationId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{48}$")]
EACReceiptId = Annotated[int, Field(strict=True, gt=0, le=9007199254740991)]

_STATES = {
    "PENDING_APPROVAL": "PENDING",
    "QUEUED": "EXECUTING",
    "LEASED": "EXECUTING",
    "DISPATCHING": "EXECUTING",
    "SUCCESS": "SUCCEEDED",
    "REJECTED": "REJECTED",
    "CANCELLED": "CANCELLED",
    "FAILED": "FAILED",
    "DENIED": "FAILED",
    "EXPIRED": "EXPIRED",
    "STALE": "STALE",
    "UNKNOWN": "UNKNOWN",
}


def _sha256_b64(value: bytes) -> str:
    encoded = base64.urlsafe_b64encode(hashlib.sha256(value).digest())
    return encoded.rstrip(b"=").decode("ascii")


def _proof_jwk(jwk: dict[str, str]) -> dict[str, str]:
    return {key: jwk[key] for key in ("e", "kty", "n")}


def proof_thumbprint(jwk: dict[str, str]) -> str:
    canonical = json.dumps(
        _proof_jwk(jwk), separators=(",", ":"), sort_keys=True
    )
    return _sha256_b64(canonical.encode("ascii"))


def sign_proof(
    key: RSAPrivateKey,
    jwk: dict[str, str],
    endpoint: str,
    token: str,
) -> str:
    return jwt.encode(
        {
            "htm": "POST",
            "htu": endpoint,
            "ath": _sha256_b64(token.encode("ascii")),
            "iat": int(time.time()),
            "jti": uuid4().hex,
        },
        key,
        algorithm="RS256",
        headers={"typ": "dpop+jwt", "jwk": _proof_jwk(jwk)},
    )


class EACApprovalStatus(BaseModel):
    invocation_id: EACInvocationId
    status: str
    expires_at: AwareDatetime | None = None
    receipt_id: EACReceiptId | None = None

    @property
    def state(self) -> str:
        state = _STATES.get(self.status)
        if state is None or (state == "SUCCEEDED") != (
            self.receipt_id is not None
        ):
            raise ValueError("Invalid EAC approval response")
        return state


class EACOAStatus(EACApprovalStatus):
    def application(self, order_id: str) -> dict[str, Any]:
        status: dict[str, Any] = {
            "id": self.invocation_id,
            "tool": "process_oa_work_order",
            "asset": order_id,
            "state": self.state,
        }
        if self.expires_at is not None:
            status["expires_at"] = self.expires_at.isoformat()
        if self.receipt_id is not None:
            status["receipt_id"] = self.receipt_id
            status["receipt"] = {"outcome": "APPLIED"}
        return status
