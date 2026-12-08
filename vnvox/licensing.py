"""Offline Ed25519 license verifier (`VNV-...`) byte-compatible with Syndicate Core Hub.

Protocol specification (matches Prompt 01 / `syndicate_core_hub/app/core/licensing.py`):
- Private key: 32 raw Ed25519 seed bytes in Base64
- Public key: 32 raw Ed25519 verify key bytes in Base64
- Payload JSON: canonical UTF-8 (`separators=(",", ":")`, `sort_keys=True`)
  with fields `app`, `exp`, `iat`, `tier`, `uid`
- Signature: raw 64-byte Ed25519 signature over canonical payload bytes
- Key string: `{PREFIX}-{BASE32_NO_PAD(payload)}.{BASE32_NO_PAD(signature)}`
- For VN-Vox & Translate: `PREFIX == "VNV"` and `payload["app"] == "vnvox"`
"""

from __future__ import annotations

import base64
import binascii
import json
import time
from dataclasses import dataclass
from typing import Any

from nacl.exceptions import BadSignatureError
from nacl.signing import SigningKey, VerifyKey

from vnvox.config import HUB_ED25519_PUBLIC_KEY_B64

APP_PREFIXES: dict[str, str] = {
    "v2o": "V2O",
    "midi": "MIDI",
    "vnvox": "VNV",
}

VNV_APP_ID = "vnvox"
VNV_PREFIX = "VNV"


@dataclass(frozen=True, slots=True)
class KeyPairB64:
    """Base64-encoded 32-byte Ed25519 key pair."""

    private_key_b64: str
    public_key_b64: str


@dataclass(frozen=True, slots=True)
class LicenseVerificationResult:
    """Outcome of offline Ed25519 license verification."""

    valid: bool
    payload: dict[str, Any] | None = None
    reason: str | None = None

    def __bool__(self) -> bool:
        return self.valid

    @property
    def is_pro(self) -> bool:
        if not self.valid or not self.payload:
            return False
        tier = str(self.payload.get("tier", "pro")).strip().lower()
        return tier != "free"

    @property
    def tier(self) -> str:
        if not self.valid or not self.payload:
            return "free"
        return str(self.payload.get("tier", "pro")).strip().lower() or "pro"

    def to_status_dict(self) -> dict[str, Any]:
        payload = self.payload or {}
        exp = int(payload.get("exp", 0)) if self.valid else 0
        return {
            "valid": self.valid,
            "is_pro": self.is_pro,
            "tier": self.tier,
            "label": "Pro Active (Offline Verified)" if self.is_pro else "Free (1 voice)",
            "uid": payload.get("uid") if self.valid else None,
            "exp": exp,
            "lifetime": bool(self.valid and exp == 0),
            "reason": self.reason,
            "limits": get_license_limits(self).to_dict(),
        }


@dataclass(frozen=True, slots=True)
class LicenseLimits:
    """Feature entitlements derived from offline license status."""

    is_pro: bool
    max_voices_per_game: int | None  # None = unlimited
    allow_custom_character_voices: bool
    allow_bridge_auto_tts: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_pro": self.is_pro,
            "max_voices_per_game": self.max_voices_per_game,
            "allow_custom_character_voices": self.allow_custom_character_voices,
            "allow_bridge_auto_tts": self.allow_bridge_auto_tts,
        }


def get_license_limits(result: LicenseVerificationResult | bool) -> LicenseLimits:
    """Compute feature limits for Free vs Pro."""
    is_pro = result.is_pro if isinstance(result, LicenseVerificationResult) else bool(result)
    if is_pro:
        return LicenseLimits(
            is_pro=True,
            max_voices_per_game=None,
            allow_custom_character_voices=True,
            allow_bridge_auto_tts=True,
        )
    return LicenseLimits(
        is_pro=False,
        max_voices_per_game=1,
        allow_custom_character_voices=False,
        allow_bridge_auto_tts=False,
    )


def generate_keypair() -> KeyPairB64:
    """Generate a fresh Ed25519 key pair encoded as raw 32-byte Base64 strings."""
    signing_key = SigningKey.generate()
    private_b64 = base64.b64encode(bytes(signing_key)).decode("ascii")
    public_b64 = base64.b64encode(bytes(signing_key.verify_key)).decode("ascii")
    return KeyPairB64(private_key_b64=private_b64, public_key_b64=public_b64)


def _decode_b64_32(value: str, label: str) -> bytes:
    try:
        raw = base64.b64decode(value.strip(), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"Invalid Base64 for {label}") from exc
    if len(raw) != 32:
        raise ValueError(f"{label} must decode to exactly 32 bytes, got {len(raw)}")
    return raw


def _b32_encode_nopad(data: bytes) -> str:
    return base64.b32encode(data).decode("ascii").rstrip("=")


def _b32_decode_nopad(data: str) -> bytes:
    pad = "=" * ((8 - len(data) % 8) % 8)
    return base64.b32decode(data + pad, casefold=False)


def issue_license(
    *,
    app_id: str,
    tier: str,
    uid: str | int,
    private_key_b64: str,
    exp_ts: int = 0,
    iat_ts: int | None = None,
) -> str:
    """Issue a signed offline Ed25519 license key (byte-identical to Core Hub)."""
    if app_id not in APP_PREFIXES:
        raise ValueError(f"Unsupported app_id for Ed25519 license: {app_id!r}")
    if not private_key_b64.strip():
        raise ValueError("private_key_b64 must not be empty")

    priv_bytes = _decode_b64_32(private_key_b64, "private_key_b64")
    signing_key = SigningKey(priv_bytes)

    payload_obj = {
        "app": app_id,
        "exp": int(exp_ts),
        "iat": int(iat_ts if iat_ts is not None else time.time()),
        "tier": str(tier),
        "uid": str(uid),
    }
    payload_bytes = json.dumps(payload_obj, separators=(",", ":"), sort_keys=True).encode("utf-8")
    signature_bytes = signing_key.sign(payload_bytes).signature
    if len(signature_bytes) != 64:
        raise RuntimeError(f"Unexpected Ed25519 signature length: {len(signature_bytes)}")

    b32_payload = _b32_encode_nopad(payload_bytes)
    b32_sig = _b32_encode_nopad(signature_bytes)
    return f"{APP_PREFIXES[app_id]}-{b32_payload}.{b32_sig}"


def verify_license(
    key_str: str,
    expected_app_id: str = VNV_APP_ID,
    public_key_b64: str = HUB_ED25519_PUBLIC_KEY_B64,
    now_ts: int | None = None,
) -> LicenseVerificationResult:
    """Verify an offline Ed25519 license key strictly offline without network access."""
    if expected_app_id not in APP_PREFIXES:
        return LicenseVerificationResult(False, None, f"Unsupported expected_app_id: {expected_app_id}")

    if not key_str or not key_str.strip():
        return LicenseVerificationResult(False, None, "No license key provided")

    try:
        pub_bytes = _decode_b64_32(public_key_b64, "HUB_ED25519_PUBLIC_KEY_B64")
    except ValueError as exc:
        return LicenseVerificationResult(False, None, str(exc))

    normalized = "".join(key_str.split()).upper()
    if "-" not in normalized:
        return LicenseVerificationResult(False, None, "Missing prefix separator '-'")

    prefix, body = normalized.split("-", 1)
    expected_prefix = APP_PREFIXES[expected_app_id]
    if prefix != expected_prefix:
        return LicenseVerificationResult(
            False, None, f"Prefix mismatch: expected {expected_prefix}, got {prefix}"
        )

    parts = body.split(".")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return LicenseVerificationResult(False, None, "Malformed payload.signature structure")

    b32_payload, b32_sig = parts
    try:
        payload_bytes = _b32_decode_nopad(b32_payload)
        sig_bytes = _b32_decode_nopad(b32_sig)
    except (binascii.Error, ValueError):
        return LicenseVerificationResult(False, None, "Invalid Base32 encoding")

    if len(sig_bytes) != 64:
        return LicenseVerificationResult(False, None, f"Invalid signature length: {len(sig_bytes)}")

    try:
        verify_key = VerifyKey(pub_bytes)
        verify_key.verify(payload_bytes, sig_bytes)
    except (BadSignatureError, ValueError):
        return LicenseVerificationResult(False, None, "Invalid Ed25519 signature")

    try:
        data = json.loads(payload_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return LicenseVerificationResult(False, None, "Invalid JSON payload")

    if not isinstance(data, dict):
        return LicenseVerificationResult(False, None, "Payload is not a JSON object")

    if data.get("app") != expected_app_id:
        return LicenseVerificationResult(
            False, None, f"Payload app mismatch: expected {expected_app_id}, got {data.get('app')}"
        )

    try:
        exp_val = int(data["exp"])
    except (KeyError, TypeError, ValueError):
        return LicenseVerificationResult(False, None, "Missing or invalid 'exp' field")

    check_now = int(now_ts if now_ts is not None else time.time())
    if exp_val != 0 and exp_val < check_now:
        return LicenseVerificationResult(False, data, "License expired")

    return LicenseVerificationResult(True, data, None)


def verify_vnvox_license(
    key_str: str,
    public_key_b64: str = HUB_ED25519_PUBLIC_KEY_B64,
    now_ts: int | None = None,
) -> LicenseVerificationResult:
    """Convenience wrapper strictly verifying `VNV-...` keys for `app == 'vnvox'`."""
    return verify_license(
        key_str=key_str,
        expected_app_id=VNV_APP_ID,
        public_key_b64=public_key_b64,
        now_ts=now_ts,
    )
