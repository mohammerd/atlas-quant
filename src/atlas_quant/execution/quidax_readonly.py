"""Read-only Quidax account inspection.

This client intentionally exposes only GET operations for the authenticated
main account. It does not create/cancel orders, transfer assets, create deposit
addresses, or expose withdrawal endpoints. A host must inject the API key from
server-side secret storage; never pass it to a model or browser.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


_BASE_URL = "https://openapi.quidax.io/exchange-open-api/api/v1"
_ORDER_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


class QuidaxReadOnlyError(RuntimeError):
    """A safe, secret-free error from the Quidax read-only client."""


def _urlopen_bytes(request: Request, timeout: float) -> bytes:
    with urlopen(request, timeout=timeout) as response:
        return response.read()


class QuidaxReadOnlyClient:
    """Minimal authenticated read-only client for a single Quidax main account.

    The token is stored privately and excluded from repr. transport is
    injectable for unit tests; production callers should use the default HTTPS
    transport and load the token from a secret manager.
    """

    __slots__ = ("_api_key", "_timeout", "_transport")

    def __init__(
        self,
        api_key: str,
        *,
        timeout: float = 15.0,
        transport: Callable[[Request, float], bytes] | None = None,
    ) -> None:
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("Quidax API key must be a non-empty string")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        self._api_key = api_key.strip()
        self._timeout = timeout
        self._transport = transport or _urlopen_bytes

    def __repr__(self) -> str:
        return f"QuidaxReadOnlyClient(timeout={self._timeout!r}, mode='read_only')"

    def fetch_wallets(self) -> dict[str, object]:
        """Fetch wallet balances for the authenticated main account (GET only)."""
        return self._get("users/me/wallets")

    def fetch_order(self, order_id: str) -> dict[str, object]:
        """Fetch one existing order by its venue ID; does not alter order state."""
        if not isinstance(order_id, str) or not _ORDER_ID.fullmatch(order_id):
            raise ValueError("order_id must be a non-empty safe identifier")
        return self._get(f"users/me/orders/{quote(order_id, safe='')}")

    def _get(self, path: str) -> dict[str, object]:
        request = Request(
            f"{_BASE_URL}/{path}",
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Accept": "application/json",
                "User-Agent": "atlas-quant/0.1.0",
            },
            method="GET",
        )
        try:
            raw = self._transport(request, self._timeout)
        except HTTPError as exc:
            # Never expose request headers or the API key in error details.
            raise QuidaxReadOnlyError(
                f"Quidax read-only request failed with HTTP status {exc.code}"
            ) from None
        except (URLError, TimeoutError, OSError) as exc:
            raise QuidaxReadOnlyError(
                f"Quidax read-only request could not complete ({type(exc).__name__})"
            ) from None

        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise QuidaxReadOnlyError("Quidax returned a non-JSON response") from None
        if not isinstance(payload, dict):
            raise QuidaxReadOnlyError("Quidax returned an unexpected response shape")
        status = payload.get("status")
        if isinstance(status, str) and status.casefold() not in {"success", "ok"}:
            raise QuidaxReadOnlyError("Quidax rejected the authenticated read-only request")
        return payload
