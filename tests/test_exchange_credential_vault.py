from uuid import uuid4

import pytest

from atlas_quant.api.exchange_credential_vault import (
    ExchangeCredentialEncryptionError,
    credential_fingerprint,
    decrypt_credentials,
    encrypt_credentials,
    parse_encryption_key,
)


def test_exchange_credentials_round_trip_and_are_not_stored_as_plaintext():
    key = bytes(range(32))
    workspace_id = uuid4()
    connection_id = uuid4()
    credentials = {
        "api_key": "binance-public-key-123456",
        "api_secret": "private-binance-secret-never-store-plain",
    }

    ciphertext = encrypt_credentials(
        credentials,
        key=key,
        workspace_id=workspace_id,
        connection_id=connection_id,
        exchange="binance_spot",
    )

    assert ciphertext.startswith("v1.")
    assert credentials["api_key"] not in ciphertext
    assert credentials["api_secret"] not in ciphertext
    assert decrypt_credentials(
        ciphertext,
        key=key,
        workspace_id=workspace_id,
        connection_id=connection_id,
        exchange="binance_spot",
    ) == credentials


def test_exchange_ciphertext_is_bound_to_workspace_connection_and_provider():
    key = bytes(range(32))
    workspace_id = uuid4()
    connection_id = uuid4()
    ciphertext = encrypt_credentials(
        {"api_key": "public-key", "api_secret": "private-secret"},
        key=key,
        workspace_id=workspace_id,
        connection_id=connection_id,
        exchange="binance_spot",
    )

    for kwargs in (
        {"workspace_id": uuid4(), "connection_id": connection_id, "exchange": "binance_spot"},
        {"workspace_id": workspace_id, "connection_id": uuid4(), "exchange": "binance_spot"},
        {"workspace_id": workspace_id, "connection_id": connection_id, "exchange": "bitget_uta"},
    ):
        with pytest.raises(ExchangeCredentialEncryptionError):
            decrypt_credentials(
                ciphertext,
                key=key,
                workspace_id=kwargs["workspace_id"],
                connection_id=kwargs["connection_id"],
                exchange=kwargs["exchange"],
            )


def test_exchange_ciphertext_cannot_be_decrypted_after_key_rotation_without_reencryption():
    workspace_id = uuid4()
    connection_id = uuid4()
    ciphertext = encrypt_credentials(
        {"api_key": "public-key", "api_secret": "private-secret"},
        key=bytes(range(32)),
        workspace_id=workspace_id,
        connection_id=connection_id,
        exchange="binance_spot",
    )

    with pytest.raises(ExchangeCredentialEncryptionError):
        decrypt_credentials(
            ciphertext,
            key=bytes(reversed(range(32))),
            workspace_id=workspace_id,
            connection_id=connection_id,
            exchange="binance_spot",
        )


def test_encryption_key_parser_requires_exactly_256_bit_hex_key():
    key_hex = "ab" * 32
    assert parse_encryption_key(key_hex) == bytes.fromhex(key_hex)

    for invalid in ("", "ab" * 31, "zz" * 32, "ab" * 33):
        with pytest.raises(ValueError):
            parse_encryption_key(invalid)


def test_credential_fingerprint_is_keyed_and_deterministic():
    api_key = "public-key-never-return-this"
    first = credential_fingerprint(api_key, b"a" * 32)
    second = credential_fingerprint(api_key, b"a" * 32)
    other_key = credential_fingerprint(api_key, b"b" * 32)

    assert first == second
    assert first != other_key
    assert api_key not in first
