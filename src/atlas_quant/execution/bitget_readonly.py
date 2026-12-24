"""Read-only Bitget Unified Trading Account (UTA) client.

Uses only signed GET requests to UTA account-info and account-assets endpoints.
No spot/margin/futures order, transfer, deposit or withdrawal endpoints are
implemented. The API key should be configured with UTA management read-only
permission and an IP allowlist.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from collections.abc import Callable, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


_BASE_URL = "https://api.bitget.com"


class BitgetReadOnlyError(RuntimeError):
    """A safe, secret-free error from Bitget's read-only client."""


def _urlopen_bytes(request: Request, timeout: float) -> bytes:
    with urlopen(request, timeout=timeout) as response:
        return response.read()


def _timestamp_ms() -> int:
    return time.time_ns() // 1_000_000


def _json_payload(raw: bytes) -> object:
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise BitgetReadOnlyError("Bitget returned a non-JSON response") from None


class BitgetUTAReadOnlyClient:
    """Read-only client for Bitget UTA account details and assets."""

    __slots__ = ("_api_key", "_api_secret", "_passphrase", "_timeout", "_transport", "_clock_ms")

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        passphrase: str,
        *,
        timeout: float = 15.0,
        transport: Callable[[Request, float], bytes] | None = None,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        for value, name in (
            (api_key, "Bitget API key"),
            (api_secret, "Bitget API secret"),
            (passphrase, "Bitget API passphrase"),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        self._api_key = api_key.strip()
        self._api_secret = api_secret.strip().encode("utf-8")
        self._passphrase = passphrase.strip()
        self._timeout = timeout
        self._transport = transport or _urlopen_bytes
        self._clock_ms = clock_ms or _timestamp_ms

    def __repr__(self) -> str:
        return f"BitgetUTAReadOnlyClient(timeout={self._timeout!r}, mode='read_only')"

    def fetch_account_info(self) -> dict[str, object]:
        """Read account key permission metadata and IP allowlist."""
        return self._get("/api/v3/account/info")

    def fetch_account_assets(self) -> dict[str, object]:
        """Read UTA assets with balance, available, locked and equity fields."""
        payload = self._get("/api/v3/account/assets")
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or not isinstance(data.get("assets"), list):
            raise BitgetReadOnlyError("Bitget returned an unexpected UTA assets response")
        return payload

    def fetch_account_settings(self) -> dict[str, object]:
        """Read and verify that Bitget reports an active Unified account mode."""
        payload = self._get("/api/v3/account/settings")
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise BitgetReadOnlyError("Bitget returned an unexpected UTA settings response")
        if data.get("accountMode") not in {"unified", "hybrid"}:
            raise BitgetReadOnlyError(
                "Bitget account is not in an active UTA mode or is switching accounts"
            )
        return payload

    def verify_read_only_permissions(self) -> dict[str, object]:
        """Fail closed unless key metadata confirms read-only and no trade/withdraw scope."""
        payload = self.fetch_account_info()
        data = payload.get("data")
        if not isinstance(data, dict):
            raise BitgetReadOnlyError("Bitget account-info response omitted permission metadata")
        if data.get("permType") != "read-only":
            raise BitgetReadOnlyError(
                "Bitget API key is not marked read-only; do not connect this key to Atlas"
            )
        permissions = data.get("permissions")
        if not isinstance(permissions, list) or any(not isinstance(item, str) for item in permissions):
            raise BitgetReadOnlyError("Bitget API key permissions are missing or malformed")
        granted = set(permissions)
        if "uta_mgt" not in granted:
            raise BitgetReadOnlyError(
                "Bitget API key is missing UTA management read permission"
            )
        if granted != {"uta_mgt"}:
            raise BitgetReadOnlyError(
                "Bitget API key has non-read permissions; only UTA management read-only is allowed"
            )
        ip_whitelist = data.get("ips")
        if not isinstance(ip_whitelist, str) or not ip_whitelist.strip():
            raise BitgetReadOnlyError(
                "Bitget API key must have an IP whitelist before Atlas can connect it"
            )
        return {
            "permType": data["permType"],
            "permissions": ["uta_mgt"],
            "ip_whitelist_configured": True,
            "withdraw_permission": False,
            "trade_permission": False,
        }

    def _get(
        self,
        path: str,
        *,
        params: Sequence[tuple[str, str]] = (),
    ) -> dict[str, object]:
        if path not in {
            "/api/v3/account/info",
            "/api/v3/account/assets",
            "/api/v3/account/settings",
        }:
            raise ValueError("unsupported Bitget UTA read-only path")
        query = urlencode(sorted(params, key=lambda item: item[0]))
        timestamp = str(self._clock_ms())
        request_path = path + (f"?{query}" if query else "")
        prehash = f"{timestamp}GET{request_path}"
        digest = hmac.new(
            self._api_secret,
            prehash.encode("utf-8"),
            hashlib.sha256,
        ).digest()
        signature = base64.b64encode(digest).decode("ascii")
        request = Request(
            f"{_BASE_URL}{request_path}",
            headers={
                "ACCESS-KEY": self._api_key,
                "ACCESS-SIGN": signature,
                "ACCESS-PASSPHRASE": self._passphrase,
                "ACCESS-TIMESTAMP": timestamp,
                "locale": "en-US",
                "Accept": "application/json",
                "User-Agent": "atlas-quant/0.1.0",
            },
            method="GET",
        )
        try:
            raw = self._transport(request, self._timeout)
        except HTTPError as exc:
            raise BitgetReadOnlyError(
                f"Bitget read-only request failed with HTTP status {exc.code}"
            ) from None
        except (URLError, TimeoutError, OSError) as exc:
            raise BitgetReadOnlyError(
                f"Bitget read-only request could not complete ({type(exc).__name__})"
            ) from None
        payload = _json_payload(raw)
        if not isinstance(payload, dict):
            raise BitgetReadOnlyError("Bitget returned an unexpected response shape")
        code = payload.get("code")
        if code != "00000":
            raise BitgetReadOnlyError(
                f"Bitget rejected the read-only request (code {code!r})"
            )
        return payload
