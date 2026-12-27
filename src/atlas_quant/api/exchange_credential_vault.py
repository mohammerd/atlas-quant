"""Authenticated encryption for private exchange API credentials.

Credentials are encrypted server-side with AES-256-GCM. The key never enters
the database, API response, browser bundle, or model-facing account snapshot.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from typing import Any
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class ExchangeCredentialEncryptionError(RuntimeError):
    """Raised when credentials cannot be safely encrypted or decrypted."""


def parse_encryption_key(value: str) -> bytes:
    """Parse a 64-character hex-encoded AES-256 key."""
    if not isinstance(value, str) or len(value) != 64:
        raise ValueError("ATLAS_EXCHANGE_ENCRYPTION_KEY must be 64 hexadecimal characters")
    try:
        key = bytes.fromhex(value)
    except ValueError:
        raise ValueError("ATLAS_EXCHANGE_ENCRYPTION_KEY must be hexadecimal") from None
    if len(key) != 32:
        raise ValueError("ATLAS_EXCHANGE_ENCRYPTION_KEY must decode to 32 bytes")
    return key


def _associated_data(workspace_id: UUID, connection_id: UUID, exchange: str, version: int) -> bytes:
    return f"atlas-exchange-v{version}|{workspace_id}|{connection_id}|{exchange}".encode()


def credential_fingerprint(api_key: str, key: bytes) -> str:
    """Create a keyed lookup fingerprint without storing the exchange API key."""
    return hmac.new(key, b"atlas-exchange-key-id|" + api_key.encode(), hashlib.sha256).hexdigest()


def encrypt_credentials(
    credentials: dict[str, str],
    *,
    key: bytes,
    workspace_id: UUID,
    connection_id: UUID,
    exchange: str,
    version: int = 1,
) -> str:
    """Encrypt a credential dictionary into a versioned, URL-safe envelope."""
    if len(key) != 32:
        raise ValueError("AES-256-GCM requires a 32-byte key")
    try:
        plaintext = json.dumps(credentials, separators=(",", ":"), ensure_ascii=True).encode()
        nonce = os.urandom(12)
        ciphertext = AESGCM(key).encrypt(
            nonce,
            plaintext,
            _associated_data(workspace_id, connection_id, exchange, version),
        )
        token = base64.urlsafe_b64encode(nonce + ciphertext).decode().rstrip("=")
        return f"v{version}.{token}"
    except (TypeError, ValueError):
        raise ExchangeCredentialEncryptionError("Could not encrypt exchange credentials") from None


def decrypt_credentials(
    encrypted: str,
    *,
    key: bytes,
    workspace_id: UUID,
    connection_id: UUID,
    exchange: str,
    version: int = 1,
) -> dict[str, str]:
    """Decrypt only when workspace, connection, provider and key version match."""
    try:
        prefix, token = encrypted.split(".", 1)
        if prefix != f"v{version}":
            raise ValueError("unsupported credential envelope version")
        token += "=" * (-len(token) % 4)
        packed = base64.urlsafe_b64decode(token.encode())
        nonce, ciphertext = packed[:12], packed[12:]
        if len(nonce) != 12 or len(ciphertext) < 16:
            raise ValueError("invalid encrypted credential envelope")
        plaintext = AESGCM(key).decrypt(
            nonce,
            ciphertext,
            _associated_data(workspace_id, connection_id, exchange, version),
        )
        value: Any = json.loads(plaintext.decode())
        if not isinstance(value, dict) or any(
            not isinstance(k, str) or not isinstance(v, str) for k, v in value.items()
        ):
            raise ValueError("invalid credential payload")
        return value
    except (ValueError, InvalidTag, UnicodeDecodeError, json.JSONDecodeError):
        raise ExchangeCredentialEncryptionError(
            "Stored exchange credentials could not be decrypted"
        ) from None
