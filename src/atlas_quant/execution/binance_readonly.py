"""Authenticated Binance Spot client with a fixed read and Spot-order endpoint allowlist.

The client supports account reads and narrowly allowlisted Spot order placement,
query and cancellation. It has no transfer, deposit or withdrawal endpoints.
Keep the HMAC secret or Ed25519 private key in server-side secret storage.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


_PRODUCTION_BASE_URL = "https://api.binance.com"
_TESTNET_BASE_URL = "https://testnet.binance.vision"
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


@dataclass(frozen=True, slots=True)
class BinanceSpotPriceSnapshot:
    """Immutable price set tagged with the Binance environment that supplied it."""

    environment: Literal["production", "testnet"]
    retrieved_at: datetime
    prices: tuple[tuple[str, Decimal], ...]

    def __post_init__(self) -> None:
        if self.environment not in {"production", "testnet"}:
            raise ValueError("price snapshot environment is invalid")
        if (
            not isinstance(self.retrieved_at, datetime)
            or self.retrieved_at.tzinfo is None
            or self.retrieved_at.utcoffset() is None
        ):
            raise ValueError("price snapshot retrieved_at must be timezone-aware")
        object.__setattr__(self, "retrieved_at", self.retrieved_at.astimezone(UTC))
        if not isinstance(self.prices, tuple) or not self.prices:
            raise ValueError("price snapshot requires an immutable non-empty price tuple")
        seen: set[str] = set()
        for entry in self.prices:
            if not isinstance(entry, tuple) or len(entry) != 2:
                raise ValueError("price snapshot entries must be (symbol, Decimal) pairs")
            symbol, price = entry
            if not isinstance(symbol, str) or not _SYMBOL.fullmatch(symbol):
                raise ValueError("price snapshot contains an invalid symbol")
            if symbol in seen:
                raise ValueError("price snapshot cannot contain duplicate symbols")
            if not isinstance(price, Decimal) or not price.is_finite() or price <= 0:
                raise ValueError("price snapshot marks must be positive finite Decimals")
            seen.add(symbol)

    def as_mapping(self) -> dict[str, Decimal]:
        """Return a fresh mapping so callers cannot mutate the stored snapshot."""
        return dict(self.prices)


class BinanceSpotClient:
    """Authenticated Spot client; writes are limited to place/cancel order endpoints."""

    __slots__ = ("_api_key", "_api_secret", "_ed25519_signer", "_key_type", "_timeout", "_transport", "_clock_ms", "_time_offset_ms", "_environment", "_base_url")

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        *,
        timeout: float = 15.0,
        transport: Callable[[Request, float], bytes] | None = None,
        clock_ms: Callable[[], int] | None = None,
        key_type: Literal["hmac", "ed25519"] = "hmac",
        environment: Literal["production", "testnet"] = "production",
    ) -> None:
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("Binance API key must be a non-empty string")
        if not isinstance(api_secret, str) or not api_secret.strip():
            raise ValueError("Binance API secret must be a non-empty string")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        if environment not in {"production", "testnet"}:
            raise ValueError("environment must be production or testnet")
        if key_type not in {"hmac", "ed25519"}:
            raise ValueError("Binance key_type must be hmac or ed25519")
        self._api_key = api_key.strip()
        self._key_type = key_type
        self._ed25519_signer: Ed25519PrivateKey | None = None
        if key_type == "ed25519":
            try:
                private_key = serialization.load_pem_private_key(
                    api_secret.strip().encode("utf-8"),
                    password=None,
                )
            except (ValueError, TypeError):
                raise ValueError("Binance Ed25519 private key must be a valid unencrypted PEM") from None
            if not isinstance(private_key, Ed25519PrivateKey):
                raise ValueError("Binance Ed25519 credentials require an Ed25519 private key")
            self._ed25519_signer = private_key
            self._api_secret = b""
        else:
            self._api_secret = api_secret.strip().encode("utf-8")
        self._timeout = timeout
        self._transport = transport or _urlopen_bytes
        self._clock_ms = clock_ms or _timestamp_ms
        self._time_offset_ms = 0
        self._environment = environment
        self._base_url = (
            _TESTNET_BASE_URL if environment == "testnet" else _PRODUCTION_BASE_URL
        )

    def __repr__(self) -> str:
        return f"BinanceSpotClient(timeout={self._timeout!r}, key_type={self._key_type!r}, environment={self._environment!r})"

    @property
    def environment(self) -> Literal["production", "testnet"]:
        """Return the immutable API environment selected when this client was built."""
        return self._environment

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

    def verify_spot_trading_permissions(self) -> dict[str, object]:
        """Require read + Spot order permission, IP restriction and no fund movement.

        Binance system-generated HMAC keys with unrestricted IP access are
        read-only. This check therefore requires a trusted-IP restriction before
        enabling order submission.
        """
        payload = self.fetch_api_restrictions()
        if payload.get("enableReading") is not True:
            raise BinanceReadOnlyError("Binance API key must have account reading enabled")
        if payload.get("enableSpotAndMarginTrading") is not True:
            raise BinanceReadOnlyError("Binance API key must have Spot trading enabled")
        if self._key_type == "hmac" and payload.get("ipRestrict") is not True:
            raise BinanceReadOnlyError(
                "Binance HMAC trading keys must be restricted to trusted IP addresses; use a self-generated Ed25519 key if fixed egress is unavailable"
            )
        forbidden = (
            "enableWithdrawals",
            "enableInternalTransfer",
            "permitsUniversalTransfer",
            "enableMargin",
            "enableFutures",
            "enableVanillaOptions",
            "enablePortfolioMarginTrading",
            "enableFixApiTrade",
        )
        enabled = [field for field in forbidden if payload.get(field) is not False]
        if enabled:
            raise BinanceReadOnlyError(
                "Binance API key has unsupported permissions enabled: " + ", ".join(enabled)
            )
        return {
            "reading": True,
            "spot_trading": True,
            "ip_restricted": payload.get("ipRestrict") is True,
            "signature_type": self._key_type,
            "withdrawals": False,
            "transfers": False,
            "margin": False,
            "futures": False,
        }

    def verify_spot_testnet_access(self) -> dict[str, object]:
        """Verify signed Testnet account access without calling unsupported /sapi."""
        if self._environment != "testnet":
            raise ValueError("Spot Testnet access checks require environment='testnet'")
        account = self.fetch_account()
        if account.get("canTrade") is not True:
            raise BinanceReadOnlyError(
                "Binance Spot Testnet account permissions do not report Spot trading enabled"
            )
        permissions = account.get("permissions")
        if isinstance(permissions, list) and "SPOT" not in permissions:
            raise BinanceReadOnlyError(
                "Binance Spot Testnet account permissions do not include the SPOT permission"
            )
        return {
            "reading": True,
            "account_spot_trading_enabled": True,
            "spot_trading": False,
            "spot_trading_verified": False,
            "key_trade_permission_verified": False,
            "verification_method": "signed_spot_account_canTrade",
            "signature_type": self._key_type,
            "ip_restricted": None,
            "withdrawals": False,
            "transfers": False,
            "margin": False,
            "futures": False,
        }

    def test_spot_order_permission(
        self,
        *,
        symbol: str = "BTCUSDT",
        quote_order_qty: str = "10",
    ) -> dict[str, object]:
        """Validate Testnet order-write permission without matching or executing an order."""
        if self._environment != "testnet":
            raise ValueError("Testnet order permission checks require environment='testnet'")
        ticker = _symbol(symbol)
        try:
            amount = Decimal(quote_order_qty)
        except (InvalidOperation, TypeError, ValueError):
            raise ValueError("quote_order_qty must be a positive decimal string") from None
        if not amount.is_finite() or amount <= 0:
            raise ValueError("quote_order_qty must be a positive decimal string")
        payload = self._signed_order_request(
            "POST",
            "/api/v3/order/test",
            [
                ("symbol", ticker),
                ("side", "BUY"),
                ("type", "MARKET"),
                ("quoteOrderQty", format(amount, "f")),
            ],
        )
        if not isinstance(payload, dict):
            raise BinanceReadOnlyError("Binance returned an unexpected Testnet order-test response")
        return {
            "validated": True,
            "matching_engine_submission": False,
            "symbol": ticker,
            "quote_order_qty": format(amount, "f"),
        }

    def test_spot_order(
        self,
        *,
        symbol: str,
        side: str,
        order_type: str,
        quantity: str,
        price: str | None = None,
        time_in_force: str = "GTC",
    ) -> dict[str, object]:
        """Validate the exact Spot order on Testnet without matching or execution."""
        if self._environment != "testnet":
            raise ValueError("Testnet order validation requires environment='testnet'")
        ticker = _symbol(symbol)
        if side not in {"BUY", "SELL"}:
            raise ValueError("side must be BUY or SELL")
        if order_type not in {"MARKET", "LIMIT"}:
            raise ValueError("order_type must be MARKET or LIMIT")
        try:
            amount = Decimal(quantity)
        except (InvalidOperation, TypeError, ValueError):
            raise ValueError("quantity must be a positive decimal string") from None
        if not amount.is_finite() or amount <= 0:
            raise ValueError("quantity must be a positive decimal string")
        params = [
            ("symbol", ticker),
            ("side", side),
            ("type", order_type),
            ("quantity", format(amount, "f")),
        ]
        if order_type == "LIMIT":
            try:
                limit_price = Decimal(price) if price is not None else Decimal(0)
            except (InvalidOperation, TypeError, ValueError):
                raise ValueError("limit orders require a positive price") from None
            if not limit_price.is_finite() or limit_price <= 0:
                raise ValueError("limit orders require a positive price")
            if time_in_force not in {"GTC", "IOC", "FOK"}:
                raise ValueError("time_in_force must be GTC, IOC or FOK")
            params.extend([
                ("price", format(limit_price, "f")),
                ("timeInForce", time_in_force),
            ])
        elif price is not None:
            raise ValueError("market orders must not specify a price")
        payload = self._signed_order_request("POST", "/api/v3/order/test", params)
        if not isinstance(payload, dict):
            raise BinanceReadOnlyError("Binance returned an unexpected Testnet order-test response")
        return {
            "validated": True,
            "matching_engine_submission": False,
            "symbol": ticker,
            "side": side,
            "order_type": order_type,
            "quantity": format(amount, "f"),
            "price": format(limit_price, "f") if order_type == "LIMIT" else None,
        }

    def fetch_account(self) -> dict[str, object]:
        """Read the authenticated Binance Spot account and balances."""
        payload = self._get("/api/v3/account", signed=True)
        if not isinstance(payload, dict):
            raise BinanceReadOnlyError("Binance returned an unexpected Spot account response")
        return payload

    def fetch_spot_symbol_universe(self) -> dict[str, tuple[str, str]]:
        """Read exchangeInfo-listed Spot-enabled symbols, including temporarily halted markets.

        This is a snapshot for updating a trusted historical symbol registry. It is
        not, by itself, proof of the symbol universe for an earlier activity window.
        """
        payload = self._get("/api/v3/exchangeInfo", signed=False)
        if not isinstance(payload, dict) or not isinstance(payload.get("symbols"), list):
            raise BinanceReadOnlyError("Binance returned an unexpected Spot exchange-info response")

        result: dict[str, tuple[str, str]] = {}
        for row in payload["symbols"]:
            if not isinstance(row, dict):
                raise BinanceReadOnlyError("Binance Spot exchange-info contains a malformed symbol row")
            symbol = row.get("symbol")
            base_asset = row.get("baseAsset")
            quote_asset = row.get("quoteAsset")
            spot_allowed = row.get("isSpotTradingAllowed")
            status = row.get("status")
            if not isinstance(spot_allowed, bool) or not isinstance(status, str):
                raise BinanceReadOnlyError("Binance Spot exchange-info omitted market eligibility fields")
            if not spot_allowed:
                continue
            try:
                ticker = _symbol(symbol)
            except (TypeError, ValueError):
                raise BinanceReadOnlyError("Binance Spot exchange-info contains an invalid symbol") from None
            if (
                not isinstance(base_asset, str)
                or not isinstance(quote_asset, str)
                or not re.fullmatch(r"[A-Z0-9]{2,20}", base_asset)
                or not re.fullmatch(r"[A-Z0-9]{2,20}", quote_asset)
                or ticker != base_asset + quote_asset
                or base_asset == quote_asset
            ):
                raise BinanceReadOnlyError("Binance Spot exchange-info contains an invalid asset pair")
            if ticker in result:
                raise BinanceReadOnlyError("Binance Spot exchange-info contains duplicate symbols")
            result[ticker] = (base_asset, quote_asset)

        if not result:
            raise BinanceReadOnlyError("Binance Spot exchange-info contains no tradable Spot symbols")
        return dict(sorted(result.items()))

    def verify_spot_symbol_trading(self, symbol: str) -> tuple[str, str]:
        """Require one exact Spot symbol whose current exchange status is TRADING."""
        ticker = _symbol(symbol)
        payload = self._get(
            "/api/v3/exchangeInfo",
            signed=False,
            params=[("symbol", ticker)],
        )
        rows = payload.get("symbols") if isinstance(payload, dict) else None
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise BinanceReadOnlyError("Binance returned incomplete metadata for the requested Spot symbol")
        row = rows[0]
        base_asset = row.get("baseAsset")
        quote_asset = row.get("quoteAsset")
        if (
            row.get("symbol") != ticker
            or row.get("status") != "TRADING"
            or row.get("isSpotTradingAllowed") is not True
            or not isinstance(base_asset, str)
            or not re.fullmatch(r"[A-Z0-9]{2,20}", base_asset)
            or not isinstance(quote_asset, str)
            or not re.fullmatch(r"[A-Z0-9]{2,20}", quote_asset)
            or ticker != base_asset + quote_asset
        ):
            raise BinanceReadOnlyError("Binance Spot symbol is not currently eligible for trading")
        return base_asset, quote_asset

    def fetch_open_orders(self, symbol: str | None = None) -> list[dict[str, object]]:
        """Read open Spot orders, optionally limited to one validated symbol."""
        params = [("symbol", _symbol(symbol))] if symbol is not None else []
        payload = self._get("/api/v3/openOrders", signed=True, params=params)
        if not isinstance(payload, list) or any(not isinstance(item, dict) for item in payload):
            raise BinanceReadOnlyError("Binance returned an unexpected open-orders response")
        return payload

    @staticmethod
    def _validate_history_window(
        start_time_ms: int | None,
        end_time_ms: int | None,
    ) -> tuple[int, int]:
        if start_time_ms is None or end_time_ms is None:
            raise ValueError("start_time_ms and end_time_ms must be provided together")
        if (
            isinstance(start_time_ms, bool)
            or not isinstance(start_time_ms, int)
            or start_time_ms < 0
        ):
            raise ValueError("start_time_ms must be a non-negative integer")
        if (
            isinstance(end_time_ms, bool)
            or not isinstance(end_time_ms, int)
            or end_time_ms < 0
        ):
            raise ValueError("end_time_ms must be a non-negative integer")
        if end_time_ms < start_time_ms:
            raise ValueError("end_time_ms must not be earlier than start_time_ms")
        if end_time_ms - start_time_ms > 24 * 60 * 60 * 1000:
            raise ValueError("history time window must not exceed 24 hours")
        return start_time_ms, end_time_ms

    def fetch_all_orders(
        self,
        symbol: str,
        *,
        start_time_ms: int,
        end_time_ms: int,
        limit: int = 1000,
    ) -> list[dict[str, object]]:
        """Read one time-bounded page of all Spot order states for a symbol."""
        start, end = self._validate_history_window(start_time_ms, end_time_ms)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be an integer between 1 and 1000")
        payload = self._get(
            "/api/v3/allOrders",
            signed=True,
            params=[
                ("symbol", _symbol(symbol)),
                ("startTime", str(start)),
                ("endTime", str(end)),
                ("limit", str(limit)),
            ],
        )
        if not isinstance(payload, list) or any(not isinstance(item, dict) for item in payload):
            raise BinanceReadOnlyError("Binance returned an unexpected all-orders response")
        return payload

    def fetch_my_trades(
        self,
        symbol: str,
        *,
        limit: int = 100,
        order_id: int | None = None,
        from_id: int | None = None,
        start_time_ms: int | None = None,
        end_time_ms: int | None = None,
    ) -> list[dict[str, object]]:
        """Read Spot fills for one symbol using an ID cursor or a bounded time window."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be an integer between 1 and 1000")
        if order_id is not None and (
            isinstance(order_id, bool) or not isinstance(order_id, int) or order_id <= 0
        ):
            raise ValueError("order_id must be a positive integer")
        if from_id is not None and (
            isinstance(from_id, bool) or not isinstance(from_id, int) or from_id < 0
        ):
            raise ValueError("from_id must be a non-negative integer")
        params = [("symbol", _symbol(symbol)), ("limit", str(limit))]
        has_time_filter = start_time_ms is not None or end_time_ms is not None
        if has_time_filter:
            start, end = self._validate_history_window(start_time_ms, end_time_ms)
            if order_id is not None or from_id is not None:
                raise ValueError("time filters cannot be combined with order_id or from_id")
            params.extend([("startTime", str(start)), ("endTime", str(end))])
        else:
            if order_id is not None:
                params.append(("orderId", str(order_id)))
            if from_id is not None:
                params.append(("fromId", str(from_id)))
        payload = self._get(
            "/api/v3/myTrades",
            signed=True,
            params=params,
        )
        if not isinstance(payload, list) or any(not isinstance(item, dict) for item in payload):
            raise BinanceReadOnlyError("Binance returned an unexpected trade-history response")
        return payload

    def _fetch_spot_ticker_data(
        self,
        symbols: Sequence[str],
    ) -> tuple[dict[str, Decimal], datetime]:
        """Fetch marks and the oldest exchange closeTime for the requested pairs."""
        if not isinstance(symbols, Sequence) or isinstance(symbols, (str, bytes)):
            raise TypeError("symbols must be a sequence of Binance Spot symbols")
        normalized = tuple(dict.fromkeys(_symbol(value) for value in symbols))
        if not normalized or len(normalized) > 100:
            raise ValueError("request between 1 and 100 unique Spot symbols")

        payload = self._get(
            "/api/v3/ticker/24hr",
            signed=False,
            params=[("symbols", json.dumps(normalized, separators=(",", ":")))],
        )
        rows = [payload] if isinstance(payload, dict) else payload
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise BinanceReadOnlyError("Binance returned an invalid Spot ticker collection")

        prices: dict[str, Decimal] = {}
        close_times: list[int] = []
        requested = set(normalized)
        for row in rows:
            symbol = row.get("symbol")
            if not isinstance(symbol, str) or symbol not in requested:
                raise BinanceReadOnlyError("Binance returned an unrequested Spot symbol")
            if symbol in prices:
                raise BinanceReadOnlyError("Binance repeated a Spot symbol in its ticker response")
            try:
                price = Decimal(str(row.get("lastPrice")))
                close_time = row.get("closeTime")
            except (InvalidOperation, TypeError, ValueError):
                raise BinanceReadOnlyError("Binance returned an invalid Spot ticker") from None
            if not price.is_finite() or price <= 0:
                raise BinanceReadOnlyError("Binance returned a non-positive Spot price")
            if (
                isinstance(close_time, bool)
                or not isinstance(close_time, int)
                or close_time <= 0
            ):
                raise BinanceReadOnlyError("Binance returned an invalid Spot ticker timestamp")
            prices[symbol] = price
            close_times.append(close_time)

        missing = requested.difference(prices)
        if missing:
            raise BinanceReadOnlyError(
                "Binance omitted requested Spot prices: " + ", ".join(sorted(missing))
            )
        try:
            oldest_close = datetime.fromtimestamp(min(close_times) / 1000, tz=UTC)
        except (ValueError, OverflowError, OSError):
            raise BinanceReadOnlyError("Binance returned an out-of-range Spot ticker timestamp") from None
        return prices, oldest_close

    def fetch_spot_prices(self, symbols: Sequence[str]) -> dict[str, Decimal]:
        """Fetch exact Spot marks from this client's selected environment."""
        prices, _ = self._fetch_spot_ticker_data(symbols)
        return prices

    def fetch_spot_price_snapshot(
        self,
        symbols: Sequence[str],
    ) -> BinanceSpotPriceSnapshot:
        """Return an environment-tagged snapshot using exchange closeTime freshness."""
        prices, close_time = self._fetch_spot_ticker_data(symbols)
        return BinanceSpotPriceSnapshot(
            environment=self._environment,
            retrieved_at=close_time,
            prices=tuple(sorted(prices.items())),
        )

    def place_spot_order(
        self,
        *,
        symbol: str,
        side: str,
        order_type: str,
        quantity: str,
        client_order_id: str,
        price: str | None = None,
        time_in_force: str = "GTC",
    ) -> dict[str, object]:
        """Place one Spot order with Atlas's stable client ID.

        The caller must complete mandate, deterministic risk, approval and kill
        switch checks before invoking this method.
        """
        ticker = _symbol(symbol)
        if side not in {"BUY", "SELL"}:
            raise ValueError("side must be BUY or SELL")
        if order_type not in {"MARKET", "LIMIT"}:
            raise ValueError("order_type must be MARKET or LIMIT")
        try:
            amount = Decimal(quantity)
        except (InvalidOperation, TypeError, ValueError):
            raise ValueError("quantity must be a positive decimal string") from None
        if not amount.is_finite() or amount <= 0:
            raise ValueError("quantity must be a positive decimal string")
        if not isinstance(client_order_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,36}", client_order_id):
            raise ValueError("client_order_id must contain 1-36 safe characters")
        if order_type == "LIMIT":
            try:
                limit_price = Decimal(price) if price is not None else Decimal(0)
            except (InvalidOperation, TypeError, ValueError):
                raise ValueError("limit orders require a positive price") from None
            if not limit_price.is_finite() or limit_price <= 0:
                raise ValueError("limit orders require a positive price")
            if time_in_force not in {"GTC", "IOC", "FOK"}:
                raise ValueError("time_in_force must be GTC, IOC or FOK")
        elif price is not None:
            raise ValueError("market orders must not specify a price")

        params = [
            ("symbol", ticker),
            ("side", side),
            ("type", order_type),
            ("quantity", quantity),
            ("newClientOrderId", client_order_id),
            ("newOrderRespType", "FULL"),
        ]
        if order_type == "LIMIT":
            params.extend([("price", str(price)), ("timeInForce", time_in_force)])
        payload = self._signed_order_request("POST", "/api/v3/order", params)
        if not isinstance(payload, dict):
            raise BinanceReadOnlyError("Binance returned an unexpected order response")
        return payload

    def fetch_order_by_client_id(self, *, symbol: str, client_order_id: str) -> dict[str, object]:
        """Reconcile one order by its stable Atlas client order ID."""
        ticker = _symbol(symbol)
        if not isinstance(client_order_id, str) or not client_order_id.strip():
            raise ValueError("client_order_id is required")
        payload = self._signed_order_request(
            "GET",
            "/api/v3/order",
            [("symbol", ticker), ("origClientOrderId", client_order_id)],
        )
        if not isinstance(payload, dict):
            raise BinanceReadOnlyError("Binance returned an unexpected order query response")
        return payload

    def cancel_order_by_client_id(self, *, symbol: str, client_order_id: str) -> dict[str, object]:
        """Cancel an order's unfilled remainder by stable Atlas client ID."""
        ticker = _symbol(symbol)
        if not isinstance(client_order_id, str) or not client_order_id.strip():
            raise ValueError("client_order_id is required")
        payload = self._signed_order_request(
            "DELETE",
            "/api/v3/order",
            [("symbol", ticker), ("origClientOrderId", client_order_id)],
        )
        if not isinstance(payload, dict):
            raise BinanceReadOnlyError("Binance returned an unexpected cancel response")
        return payload

    def _sign(self, payload: str) -> str:
        """Sign the canonical query using the configured Binance key type."""
        raw = payload.encode("utf-8")
        if self._key_type == "ed25519":
            if self._ed25519_signer is None:
                raise BinanceReadOnlyError("Binance Ed25519 private key is unavailable")
            return base64.b64encode(self._ed25519_signer.sign(raw)).decode("ascii")
        return hmac.new(self._api_secret, raw, hashlib.sha256).hexdigest()

    def _signed_order_request(
        self,
        method: str,
        path: str,
        params: Sequence[tuple[str, str]],
    ) -> object:
        """Signed order endpoint allowlist; deliberately excludes all wallet routes."""
        if method not in {"GET", "POST", "DELETE"} or path not in {
            "/api/v3/order",
            "/api/v3/order/test",
        }:
            raise ValueError("unsupported Binance Spot trading operation")
        if path == "/api/v3/order/test" and (method != "POST" or self._environment != "testnet"):
            raise ValueError("Binance order-test is only available as a Testnet POST")
        query_params = list(params)
        query_params.extend([
            ("recvWindow", "5000"),
            ("timestamp", str(self._clock_ms() + self._time_offset_ms)),
        ])
        query = urlencode(query_params)
        signature = self._sign(query)
        request = Request(
            f"{self._base_url}{path}?{query}&{urlencode({'signature': signature})}",
            headers={
                "X-MBX-APIKEY": self._api_key,
                "Accept": "application/json",
                "User-Agent": "atlas-quant/0.1.0",
            },
            method=method,
        )
        try:
            raw = self._transport(request, self._timeout)
        except HTTPError as exc:
            raise BinanceReadOnlyError(
                f"Binance order request failed with HTTP status {exc.code}"
            ) from None
        except (URLError, TimeoutError, OSError) as exc:
            raise BinanceReadOnlyError(
                f"Binance order request could not complete ({type(exc).__name__})"
            ) from None
        payload = _json_payload(raw)
        if isinstance(payload, dict) and isinstance(payload.get("code"), int) and payload["code"] < 0:
            raise BinanceReadOnlyError(
                f"Binance rejected the order request (error code {payload['code']})"
            )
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
            "/api/v3/exchangeInfo",
            "/api/v3/openOrders",
            "/api/v3/allOrders",
            "/api/v3/myTrades",
            "/api/v3/ticker/24hr",
            "/sapi/v1/account/apiRestrictions",
        }
        if path not in allowed_paths:
            raise ValueError("unsupported Binance read-only path")
        if self._environment == "testnet" and path.startswith("/sapi/"):
            raise ValueError("Binance Spot Testnet does not support SAPI endpoints")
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
            signature = self._sign(query)
            signed_signature = urlencode({"signature": signature})
            query = f"{query}&{signed_signature}" if query else signed_signature
            headers["X-MBX-APIKEY"] = self._api_key
        else:
            query = urlencode(query_params)
        request = Request(
            f"{self._base_url}{path}" + (f"?{query}" if query else ""),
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


# Backwards-compatible import name. New code should use BinanceSpotClient.
BinanceSpotReadOnlyClient = BinanceSpotClient
