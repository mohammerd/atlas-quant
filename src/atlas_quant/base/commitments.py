"""Salted, domain-separated commitments for private Atlas research records.

The bundle stays off-chain. Only its 32-byte commitment should be published.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
import secrets
from collections.abc import Mapping

SCHEMA_VERSION = "atlas.research-commitment.v1"
HASH_ALGORITHM = "sha256"
DOMAIN_SEPARATOR = b"atlas.research-commitment.v1\x00"
SALT_BYTES = 32
_COMMITMENT_PATTERN = re.compile(r"^0x[0-9a-f]{64}$")
_SALT_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_REQUIRED_FIELDS = {
    "schema_version",
    "hash_algorithm",
    "salt_hex",
    "payload",
    "commitment",
}


def _validate_json_value(value: object, path: str = "payload") -> None:
    if value is None or isinstance(value, (str, bool)):
        return
    if isinstance(value, int):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{path} contains a non-finite number")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _validate_json_value(item, f"{path}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{path} contains a non-string object key")
            _validate_json_value(item, f"{path}.{key}")
        return
    raise ValueError(f"{path} contains a value that is not JSON-compatible")


def _canonical_payload(payload: Mapping[str, object]) -> tuple[dict[str, object], bytes]:
    if not isinstance(payload, Mapping):
        raise ValueError("payload must be a JSON object")
    copied = dict(payload)
    _validate_json_value(copied)
    try:
        canonical = json.dumps(
            copied,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("payload must be a finite JSON object") from exc
    normalized = json.loads(canonical)
    if not isinstance(normalized, dict):
        raise ValueError("payload must be a JSON object")
    return normalized, canonical.encode("utf-8")


def _digest(salt: bytes, payload_bytes: bytes) -> str:
    return "0x" + hashlib.sha256(
        DOMAIN_SEPARATOR + salt + payload_bytes
    ).hexdigest()


def build_research_commitment(
    payload: Mapping[str, object],
    *,
    salt: bytes | None = None,
) -> dict[str, object]:
    """Create a portable private bundle and its 32-byte on-chain commitment.

    Pass a salt only for deterministic tests or controlled recovery. Normal
    callers should allow the function to generate a cryptographically random salt.
    """
    normalized, payload_bytes = _canonical_payload(payload)
    chosen_salt = secrets.token_bytes(SALT_BYTES) if salt is None else salt
    if not isinstance(chosen_salt, bytes) or len(chosen_salt) != SALT_BYTES:
        raise ValueError(f"salt must be exactly {SALT_BYTES} bytes")
    return {
        "schema_version": SCHEMA_VERSION,
        "hash_algorithm": HASH_ALGORITHM,
        "salt_hex": chosen_salt.hex(),
        "payload": normalized,
        "commitment": _digest(chosen_salt, payload_bytes),
    }


def verify_research_commitment(bundle: object) -> bool:
    """Return whether a well-formed private bundle reproduces its commitment.

    Malformed bundles raise ValueError; a well-formed bundle with a changed
    payload, salt, or digest returns False.
    """
    if not isinstance(bundle, Mapping):
        raise ValueError("proof bundle must be a JSON object")
    if set(bundle.keys()) != _REQUIRED_FIELDS:
        raise ValueError("proof bundle has missing or unexpected fields")
    if bundle.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("unsupported proof bundle schema")
    if bundle.get("hash_algorithm") != HASH_ALGORITHM:
        raise ValueError("unsupported commitment hash algorithm")

    salt_hex = bundle.get("salt_hex")
    commitment = bundle.get("commitment")
    payload = bundle.get("payload")
    if not isinstance(salt_hex, str) or not _SALT_PATTERN.fullmatch(salt_hex):
        raise ValueError("proof bundle salt must be 32 bytes of lowercase hex")
    if not isinstance(commitment, str) or not _COMMITMENT_PATTERN.fullmatch(commitment):
        raise ValueError("proof bundle commitment must be a 32-byte 0x-prefixed digest")
    if not isinstance(payload, Mapping):
        raise ValueError("proof bundle payload must be a JSON object")

    normalized, payload_bytes = _canonical_payload(payload)
    if normalized != dict(payload):
        raise ValueError("proof bundle payload is not in normalized JSON form")
    expected = _digest(bytes.fromhex(salt_hex), payload_bytes)
    return hmac.compare_digest(expected, commitment)
