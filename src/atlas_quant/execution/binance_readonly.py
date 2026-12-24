"""Read-only Binance Spot account client using signed USER_DATA GET endpoints.

The client deliberately has no trading, transfer, deposit or withdrawal
methods. Use an API key configured for reading only; keep its secret in
server-side secret storage and never expose it to a browser or language model.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from collections.abc import Callable, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


_BASE_URL = "https://api.binance.com"
_SYMBOL = re.compile(r"^[A-Z0-9]{2,32}$")


class BinanceReadOnlyError(RuntimeError):
    """A safe, secret-free error from Binance's read-only client."""


def _urlopen_bytes(request: Request, timeout: float) -> bytes:
    with urlopen(request, timeout=timeout) as response:
        return response.read()


def _timestamp_ms() -> int:
    return time.time_ns() // 1_000_000


def _symbol(value: str) -> str:
    if not isinstance(value, str) or not _SYMBOL.fullmatch(value.upper()):
        raise ValueError("symbol must be 2-32 alphanumeric characters")
    return value.upper()


def _json_payload(raw: bytes) -> object:
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise BinanceReadOnlyError("Binance returned a non-JSON response") from None


class BinanceSpotReadOnlyClient:
    """A minimal account-read client. All private requests are HTTP GET only."""

    __slots__ = ("_api_key", "_api_secret", "_timeout", "_transport", "_clock_ms", "_time_offset_ms")

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        *,
        timeout: float = 15.0,
        transport: Callable[[Request, float], bytes] | None = None,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("Binance API key must be a non-empty string")
        if not isinstance(api_secret, str) or not api_secret.strip():
            raise ValueError("Binance API secret must be a non-empty string")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        self._api_key = api_key.strip()
        self._api_secret = api_secret.strip().encode("utf-8")
        self._timeout = timeout
        self._transport = transport or _urlopen_bytes
        self._clock_ms = clock_ms or _timestamp_ms
        self._time_offset_ms = 0

    def __repr__(self) -> str:
        return f"BinanceSpotReadOnlyClient(timeout={self._timeout!r}, mode='read_only')"

    def sync_server_time(self) -> dict[str, object]:
        """Synchronize the local request clock with Binance's public server time."""
        payload = self._get("/api/v3/time", signed=False)
        if not isinstance(payload, dict) or not isinstance(payload.get("serverTime"), int):
            raise BinanceReadOnlyError("Binance returned an invalid server-time response")
        self._time_offset_ms = payload["serverTime"] - self._clock_ms()
        return payload

    def fetch_api_restrictions(self) -> dict[str, object]:
        """Read this API key's enabled permissions and IP restriction status."""
        payload = self._get("/sapi/v1/account/apiRestrictions", signed=True)
        if not isinstance(payload, dict):
            raise BinanceReadOnlyError("Binance returned unexpected API key permission metadata")
        return payload

    def verify_read_only_permissions(self) -> dict[str, object]:
        """Fail closed if the API key has trading, transfer, or withdrawal scopes."""
        payload = self.fetch_api_restrictions()
        if payload.get("enableReading") is not True:
            raise BinanceReadOnlyError("Binance API key does not have reading permission enabled")
        restricted = (
            "enableWithdrawals",
            "enableInternalTransfer",
            "permitsUniversalTransfer",
            "enableMargin",
            "enableFutures",
            "enableVanillaOptions",
            "enableSpotAndMarginTrading",
            "enablePortfolioMarginTrading",
            "enableFixApiTrade",
        )
        enabled = [field for field in restricted if payload.get(field) is True]
        if enabled:
            raise BinanceReadOnlyError(
                "Binance API key has non-read permissions enabled: " + ", ".join(enabled)
            )
        return {
            "reading": True,
            "ip_restricted": payload.get("ipRestrict") is True,
            "withdrawals": False,
            "transfers": False,
            "trading": False,
        }

    def fetch_account(self) -> dict[str, object]:
        """Read Spot balances and account flags through GET /api/v3/account."""
        payload = self._get("/api/v3/account", signed=True)
        if not isinstance(payload, dict) or not isinstance(payload.get("balances"), list):
            raise BinanceReadOnlyError("Binance returned an unexpected Spot account response")
        return payload

    def fetch_open_orders(self, symbol: str | None = None) -> list[dict[str, object]]:
        """Read current Spot open orders. This method never changes order state."""
        params: list[tuple[str, str]] = []
        if symbol is not None:
            params.append(("symbol", _symbol(symbol)))
        payload = self._get("/api/v3/openOrders", signed=True, params=params)
        if not isinstance(payload, list) or any(not isinstance(item, dict) for item in payload):
            raise BinanceReadOnlyError("Binance returned an unexpected open-orders response")
        return payload

    def fetch_my_trades(self, symbol: str, *, limit: int = 100) -> list[dict[str, object]]:
        """Read recent Spot fills for one symbol; maximum page size is 1,000."""
        ticker = _symbol(symbol)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be an integer between 1 and 1000")
        payload = self._get(
            "/api/v3/myTrades",
            signed=True,
            params=[("symbol", ticker), ("limit", str(limit))],
        )
        if not isinstance(payload, list) or any(not isinstance(item, dict) for item in payload):
            raise BinanceReadOnlyError("Binance returned an unexpected trades response")
        return payload

    def _get(
        self,
        path: str,
        *,
        signed: bool,
        params: Sequence[tuple[str, str]] = (),
    ) -> object:
        allowed_paths = {
            "/api/v3/time",
            "/api/v3/account",
            "/api/v3/openOrders",
            "/api/v3/myTrades",
            "/sapi/v1/account/apiRestrictions",
        }
        if path not in allowed_paths:
            raise ValueError("unsupported Binance read-only path")
        query_params = list(params)
        headers = {
            "Accept": "application/json",
            "User-Agent": "atlas-quant/0.1.0",
        }
        if signed:
            query_params.extend([
                ("recvWindow", "5000"),
                ("timestamp", str(self._clock_ms() + self._time_offset_ms)),
            ])
            query = urlencode(query_params)
            signature = hmac.new(
                self._api_secret,
                query.encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()
            query = f"{query}&signature={signature}" if query else f"signature={signature}"
            headers["X-MBX-APIKEY"] = self._api_key
        else:
            query = urlencode(query_params)
        request = Request(
            f"{_BASE_URL}{path}" + (f"?{query}" if query else ""),
            headers=headers,
            method="GET",
        )
        try:
            raw = self._transport(request, self._timeout)
        except HTTPError as exc:
            raise BinanceReadOnlyError(
                f"Binance read-only request failed with HTTP status {exc.code}"
            ) from None
        except (URLError, TimeoutError, OSError) as exc:
            raise BinanceReadOnlyError(
                f"Binance read-only request could not complete ({type(exc).__name__})"
            ) from None
        payload = _json_payload(raw)
        if isinstance(payload, dict) and isinstance(payload.get("code"), int) and payload["code"] < 0:
            raise BinanceReadOnlyError(
                f"Binance rejected the read-only request (error code {payload['code']})"
            )
        return payload
