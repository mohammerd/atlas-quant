"""Authenticated Bitget UTA client with a Spot-only order allowlist.

Uses signed UTA account reads and a strict Spot-only order endpoint allowlist.
Use separate API keys: read-only UTA management for account balances, and
read/write UTA trade for Spot orders. Neither key receives withdrawal, transfer,
or account-management write permission.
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
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


_BASE_URL = "https://api.bitget.com"


class BitgetReadOnlyError(RuntimeError):
    """A safe, secret-free error from Bitget account or Spot order access."""

@dataclass(frozen=True, slots=True)
class BitgetSpotActivityWindow:
    """Account-wide Spot activity with explicit API-retention coverage."""

    start_time_ms: int
    end_time_ms: int
    orders: tuple[dict[str, object], ...]
    fills: tuple[dict[str, object], ...]
    orders_complete: bool
    fills_complete: bool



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


class BitgetUTAClient:
    """Bitget UTA client with separate-key account reads and Spot trade access."""

    __slots__ = ("_api_key", "_api_secret", "_passphrase", "_environment", "_timeout", "_transport", "_clock_ms", "_account_scope_verified", "_trade_scope_verified")

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        passphrase: str,
        *,
        environment: str = "production",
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
        if environment not in {"production", "demo"}:
            raise ValueError("Bitget environment must be production or demo")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        self._api_key = api_key.strip()
        self._environment = environment
        self._api_secret = api_secret.strip().encode("utf-8")
        self._passphrase = passphrase.strip()
        self._timeout = timeout
        self._transport = transport or _urlopen_bytes
        self._clock_ms = clock_ms or _timestamp_ms
        self._account_scope_verified = False
        self._trade_scope_verified = False

    def __repr__(self) -> str:
        return f"BitgetUTAClient(environment={self._environment!r}, timeout={self._timeout!r}, mode='spot_trade_only')"

    @property
    def environment(self) -> str:
        """Return the configured Bitget UTA environment without exposing credentials."""
        return self._environment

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

    def verify_account_read_permissions(self) -> dict[str, object]:
        """Require a read-only UTA management key for balances and account settings."""
        payload = self.fetch_account_info()
        data = payload.get("data")
        if not isinstance(data, dict):
            raise BitgetReadOnlyError("Bitget account-info response omitted permission metadata")
        permissions = data.get("permissions")
        if (
            data.get("permType") != "read-only"
            or not isinstance(permissions, list)
            or set(permissions) != {"uta_mgt"}
        ):
            raise BitgetReadOnlyError(
                "Bitget account key must be read-only with UTA management permission only"
            )
        ip_whitelist = data.get("ips")
        if not isinstance(ip_whitelist, str) or not ip_whitelist.strip():
            raise BitgetReadOnlyError(
                "Bitget account-read key must have a trusted IP whitelist"
            )
        user_id = data.get("userId")
        if not isinstance(user_id, str) or not user_id:
            raise BitgetReadOnlyError("Bitget account-read key response omitted the account UID")
        self._account_scope_verified = True
        return {
            "user_id": user_id,
            "permType": "read-only",
            "permissions": ["uta_mgt"],
            "ip_whitelist_configured": True,
            "account_read": True,
            "trading": False,
            "withdraw_permission": False,
            "transfer_permission": False,
        }

    def verify_spot_trading_permissions(self) -> dict[str, object]:
        """Require a read/write UTA trade key with no management or fund scopes."""
        payload = self.fetch_account_info()
        data = payload.get("data")
        if not isinstance(data, dict):
            raise BitgetReadOnlyError("Bitget account-info response omitted permission metadata")
        permissions = data.get("permissions")
        if (
            data.get("permType") != "read-and-write"
            or not isinstance(permissions, list)
            or set(permissions) != {"uta_trade"}
        ):
            raise BitgetReadOnlyError(
                "Bitget trading key must be read-and-write with UTA trade permission only"
            )
        ip_whitelist = data.get("ips")
        if not isinstance(ip_whitelist, str) or not ip_whitelist.strip():
            raise BitgetReadOnlyError(
                "Bitget trading key must have a trusted IP whitelist before Atlas can connect it"
            )
        user_id = data.get("userId")
        if not isinstance(user_id, str) or not user_id:
            raise BitgetReadOnlyError("Bitget trading key response omitted the account UID")
        self._trade_scope_verified = True
        return {
            "user_id": user_id,
            "permType": "read-and-write",
            "permissions": ["uta_trade"],
            "ip_whitelist_configured": True,
            "spot_trading": True,
            "withdraw_permission": False,
            "transfer_permission": False,
            "management_write_scope": False,
            "atlas_order_scope": "SPOT",
        }

    def fetch_open_orders(
        self, *, symbol: str | None = None, limit: int = 100
    ) -> dict[str, object]:
        """Read open Spot orders; requires the UTA trade read scope."""
        self._require_trade_read_scope()
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer between 1 and 100")
        params = [("category", "SPOT"), ("limit", str(limit))]
        if symbol is not None:
            params.append(("symbol", self._validated_symbol(symbol)))
        payload = self._get("/api/v3/trade/unfilled-orders", params=params)
        self._validate_trade_list(payload, "open-orders")
        return payload

    def fetch_order_history(
        self,
        *,
        symbol: str | None = None,
        start_time_ms: int,
        end_time_ms: int,
        limit: int = 100,
        cursor: str | None = None,
    ) -> dict[str, object]:
        """Read one Spot order-history page for a bounded period within 30 days."""
        self._require_trade_read_scope()
        self._validate_time_window(start_time_ms, end_time_ms)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer between 1 and 100")
        if cursor is not None and (
            not isinstance(cursor, str) or not cursor or len(cursor) > 512
        ):
            raise ValueError("cursor must be a non-empty string of at most 512 characters")
        params = [
            ("category", "SPOT"),
            ("startTime", str(start_time_ms)),
            ("endTime", str(end_time_ms)),
            ("limit", str(limit)),
        ]
        if symbol is not None:
            params.append(("symbol", self._validated_symbol(symbol)))
        if cursor is not None:
            params.append(("cursor", cursor))
        payload = self._get("/api/v3/trade/history-orders", params=params)
        self._validate_trade_list(payload, "order-history")
        return payload

    def fetch_fills(
        self,
        *,
        symbol: str | None = None,
        order_id: str | None = None,
        start_time_ms: int | None = None,
        end_time_ms: int | None = None,
        cursor: str | None = None,
        limit: int = 100,
    ) -> dict[str, object]:
        """Read UTA Spot fills for one order or one bounded time window."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer between 1 and 100")
        validated_symbol = self._validated_symbol(symbol) if symbol is not None else None
        if order_id is not None and (
            not isinstance(order_id, str) or not order_id.strip() or len(order_id) > 128
        ):
            raise ValueError("order_id must be a non-empty venue order identifier")
        if (start_time_ms is None) != (end_time_ms is None):
            raise ValueError("start_time_ms and end_time_ms must be supplied together")
        if order_id is None and start_time_ms is None:
            raise ValueError("fills require an order_id or a bounded time window")
        if start_time_ms is not None and end_time_ms is not None:
            self._validate_time_window(start_time_ms, end_time_ms)
        if cursor is not None and (not isinstance(cursor, str) or len(cursor) > 512):
            raise ValueError("cursor must be a string of at most 512 characters")
        self._require_trade_read_scope()
        params = [("category", "SPOT"), ("limit", str(limit))]
        if order_id is not None:
            params.append(("orderId", order_id))
        if start_time_ms is not None and end_time_ms is not None:
            params.extend([
                ("startTime", str(start_time_ms)),
                ("endTime", str(end_time_ms)),
            ])
        if validated_symbol is not None:
            params.append(("symbol", validated_symbol))
        if cursor:
            params.append(("cursor", cursor))
        payload = self._get("/api/v3/trade/fills", params=params)
        self._validate_trade_list(payload, "fills")
        return payload

    def fetch_all_spot_activity(
        self,
        *,
        start_time_ms: int,
        end_time_ms: int,
        limit: int = 100,
        max_pages: int = 100,
    ) -> BitgetSpotActivityWindow:
        """Fetch account-wide UTA Spot orders and fills for one bounded window.

        Bitget permits account-wide SPOT history queries without a symbol. Every
        page must be traversed and cross-linked. Fill history is complete only
        for the requested window; order history is considered complete only
        while the provider's two-hour cancelled-order retention can cover the
        entire window. The hard page limit fails closed on truncation.
        """
        self._validate_time_window(start_time_ms, end_time_ms)
        now_ms = self._clock_ms()
        if end_time_ms > now_ms:
            raise ValueError("activity end_time_ms cannot be in the future")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer between 1 and 100")
        if isinstance(max_pages, bool) or not isinstance(max_pages, int) or not 1 <= max_pages <= 100:
            raise ValueError("max_pages must be an integer between 1 and 100")

        def collect_pages(fetch_page, label: str, identifier_field: str) -> tuple[dict[str, object], ...]:
            collected: dict[str, dict[str, object]] = {}
            seen_cursors: set[str] = set()
            cursor: str | None = None
            for _ in range(max_pages):
                payload = fetch_page(cursor)
                data = payload.get("data")
                if not isinstance(data, dict) or not isinstance(data.get("list"), list):
                    raise BitgetReadOnlyError(f"Bitget returned an invalid {label} page")
                rows = data["list"]
                for row in rows:
                    if not isinstance(row, dict):
                        raise BitgetReadOnlyError(f"Bitget returned a malformed {label} record")
                    identifier = row.get(identifier_field)
                    if not isinstance(identifier, str) or not identifier.strip():
                        raise BitgetReadOnlyError(
                            f"Bitget {label} record omitted its {identifier_field}"
                        )
                    if row.get("category") != "SPOT":
                        raise BitgetReadOnlyError(
                            f"Bitget {label} response contained a non-Spot record"
                        )
                    symbol = row.get("symbol")
                    if not isinstance(symbol, str):
                        raise BitgetReadOnlyError(
                            f"Bitget {label} record omitted its symbol"
                        )
                    self._validated_symbol(symbol)
                    timestamp_field = "createdTime"
                    raw_timestamp = row.get(timestamp_field)
                    try:
                        timestamp_ms = int(raw_timestamp)
                    except (TypeError, ValueError, OverflowError):
                        raise BitgetReadOnlyError(
                            f"Bitget {label} record has an invalid {timestamp_field}"
                        ) from None
                    if not start_time_ms <= timestamp_ms <= end_time_ms:
                        raise BitgetReadOnlyError(
                            f"Bitget {label} record is outside the requested time window"
                        )
                    previous = collected.get(identifier)
                    if previous is not None and previous != row:
                        raise BitgetReadOnlyError(
                            f"Bitget {label} history contains conflicting duplicate identifiers"
                        )
                    collected[identifier] = row

                next_cursor = data.get("cursor") or payload.get("cursor")
                if next_cursor is None or next_cursor == "":
                    return tuple(collected[key] for key in sorted(collected))
                if not isinstance(next_cursor, str) or len(next_cursor) > 512:
                    raise BitgetReadOnlyError(f"Bitget {label} page returned an invalid cursor")
                if next_cursor in seen_cursors or next_cursor == cursor:
                    raise BitgetReadOnlyError(f"Bitget {label} pagination repeated a cursor")
                if not rows:
                    raise BitgetReadOnlyError(
                        f"Bitget {label} returned an empty page with more pages available"
                    )
                seen_cursors.add(next_cursor)
                cursor = next_cursor
            raise BitgetReadOnlyError(
                f"Bitget {label} history exceeded the configured {max_pages}-page limit"
            )

        orders = collect_pages(
            lambda cursor: self.fetch_order_history(
                start_time_ms=start_time_ms,
                end_time_ms=end_time_ms,
                limit=limit,
                cursor=cursor,
            ),
            "Spot order history",
            "orderId",
        )
        fills = collect_pages(
            lambda cursor: self.fetch_fills(
                start_time_ms=start_time_ms,
                end_time_ms=end_time_ms,
                limit=limit,
                cursor=cursor,
            ),
            "Spot fill history",
            "execId",
        )

        orders_by_id = {row["orderId"]: row for row in orders}
        for fill in fills:
            order_id = fill.get("orderId")
            order = orders_by_id.get(order_id)
            if order is None:
                raise BitgetReadOnlyError(
                    "Bitget returned a Spot fill without its matching account-wide order record"
                )
            if (
                fill.get("symbol") != order.get("symbol")
                or fill.get("clientOid") != order.get("clientOid")
                or fill.get("side") != order.get("side")
            ):
                raise BitgetReadOnlyError(
                    "Bitget Spot fill does not match its order symbol, client ID or side"
                )
        return BitgetSpotActivityWindow(
            start_time_ms=start_time_ms,
            end_time_ms=end_time_ms,
            orders=orders,
            fills=fills,
            orders_complete=start_time_ms >= now_ms - 2 * 60 * 60 * 1000,
            fills_complete=start_time_ms >= now_ms - 90 * 24 * 60 * 60 * 1000,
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
        time_in_force: str = "gtc",
    ) -> dict[str, object]:
        """Place a UTA Spot order using the stable Atlas client order ID."""
        self._require_trade_write_scope()
        ticker = self._validated_symbol(symbol)
        normalized_side = side.lower()
        normalized_type = order_type.lower()
        if normalized_side not in {"buy", "sell"}:
            raise ValueError("side must be buy or sell")
        if normalized_type not in {"market", "limit"}:
            raise ValueError("order_type must be market or limit")
        try:
            amount = Decimal(quantity)
        except (InvalidOperation, TypeError, ValueError):
            raise ValueError("quantity must be a positive decimal string") from None
        if not amount.is_finite() or amount <= 0:
            raise ValueError("quantity must be a positive decimal string")
        if not isinstance(client_order_id, str) or not re.fullmatch(
            r"[.A-Z:/a-z0-9_-]{1,32}", client_order_id
        ):
            raise ValueError("client_order_id must match Bitget's 1-32 character clientOid format")
        body: dict[str, str] = {
            "category": "SPOT",
            "symbol": ticker,
            "orderType": normalized_type,
            "qty": str(quantity),
            "side": normalized_side,
            "clientOid": client_order_id,
        }
        if normalized_type == "limit":
            if price is None:
                raise ValueError("limit orders require price")
            try:
                price_value = Decimal(price)
            except (InvalidOperation, TypeError, ValueError):
                raise ValueError("price must be a positive decimal string") from None
            if not price_value.is_finite() or price_value <= 0:
                raise ValueError("price must be a positive decimal string")
            if time_in_force not in {"gtc", "ioc", "fok", "post_only"}:
                raise ValueError("unsupported Spot limit time-in-force")
            body["price"] = str(price)
            body["timeInForce"] = time_in_force
        elif price is not None:
            raise ValueError("market orders must not specify price")
        return self._post_json("/api/v3/trade/place-order", body)

    def fetch_order_by_client_id(self, *, client_order_id: str) -> dict[str, object]:
        """Reconcile a Spot order by Bitget clientOid."""
        self._require_trade_read_scope()
        if not isinstance(client_order_id, str) or not re.fullmatch(
            r"[.A-Z:/a-z0-9_-]{1,32}", client_order_id
        ):
            raise ValueError("client_order_id must match Bitget's clientOid format")
        payload = self._get(
            "/api/v3/trade/order-info",
            params=(("category", "SPOT"), ("clientOid", client_order_id)),
        )
        if not isinstance(payload.get("data"), dict):
            raise BitgetReadOnlyError("Bitget returned an unexpected order query response")
        return payload

    def cancel_order_by_client_id(self, *, client_order_id: str) -> dict[str, object]:
        """Cancel one UTA Spot order by Bitget clientOid."""
        self._require_trade_write_scope()
        if not isinstance(client_order_id, str) or not re.fullmatch(
            r"[.A-Z:/a-z0-9_-]{1,32}", client_order_id
        ):
            raise ValueError("client_order_id must match Bitget's clientOid format")
        return self._post_json(
            "/api/v3/trade/cancel-order",
            {"category": "SPOT", "clientOid": client_order_id},
        )

    def _require_trade_write_scope(self) -> None:
        """Require the separate read/write UTA trade key, never a management key."""
        if self._trade_scope_verified:
            return
        payload = self.fetch_account_info()
        data = payload.get("data")
        permissions = data.get("permissions") if isinstance(data, dict) else None
        if (
            not isinstance(data, dict)
            or data.get("permType") != "read-and-write"
            or not isinstance(permissions, list)
            or set(permissions) != {"uta_trade"}
            or not isinstance(data.get("ips"), str)
            or not data.get("ips", "").strip()
        ):
            raise BitgetReadOnlyError(
                "Bitget UTA Spot order permission requires a trade-only read/write key with IP whitelist"
            )

    def _post_json(self, path: str, body: dict[str, str]) -> dict[str, object]:
        """POST allowlisted UTA Spot order routes; no account or wallet mutation routes."""
        if path not in {"/api/v3/trade/place-order", "/api/v3/trade/cancel-order"}:
            raise ValueError("unsupported Bitget Spot order operation")
        payload = self._request("POST", path, body=body)
        data = payload.get("data")
        if path.endswith("place-order") and not isinstance(data, dict):
            raise BitgetReadOnlyError("Bitget accepted no parseable order acknowledgement")
        if not isinstance(data, dict):
            raise BitgetReadOnlyError("Bitget returned an unexpected order operation response")
        return payload

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Sequence[tuple[str, str]] = (),
        body: dict[str, str] | None = None,
    ) -> dict[str, object]:
        """Sign a fixed allowlist of account reads and Spot order routes."""
        allowed = {
            ("GET", "/api/v3/account/info"),
            ("GET", "/api/v3/account/assets"),
            ("GET", "/api/v3/account/settings"),
            ("GET", "/api/v3/trade/unfilled-orders"),
            ("GET", "/api/v3/trade/history-orders"),
            ("GET", "/api/v3/trade/fills"),
            ("GET", "/api/v3/trade/order-info"),
            ("POST", "/api/v3/trade/place-order"),
            ("POST", "/api/v3/trade/cancel-order"),
        }
        if (method, path) not in allowed:
            raise ValueError("unsupported Bitget UTA API operation")
        query = urlencode(sorted(params, key=lambda item: item[0]))
        request_path = path + (f"?{query}" if query else "")
        body_text = json.dumps(body, separators=(",", ":"), ensure_ascii=True) if body else ""
        timestamp = str(self._clock_ms())
        prehash = f"{timestamp}{method}{request_path}{body_text}"
        digest = hmac.new(
            self._api_secret,
            prehash.encode("utf-8"),
            hashlib.sha256,
        ).digest()
        signature = base64.b64encode(digest).decode("ascii")
        headers = {
            "ACCESS-KEY": self._api_key,
            "ACCESS-SIGN": signature,
            "ACCESS-PASSPHRASE": self._passphrase,
            "ACCESS-TIMESTAMP": timestamp,
            "locale": "en-US",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "atlas-quant/0.1.0",
        }
        if self._environment == "demo":
            # Bitget requires Demo API keys and this header for Demo Trading REST.
            headers["paptrading"] = "1"
        request = Request(
            f"{_BASE_URL}{request_path}",
            data=body_text.encode("utf-8") if body_text else None,
            headers=headers,
            method=method,
        )
        try:
            raw = self._transport(request, self._timeout)
        except HTTPError as exc:
            raise BitgetReadOnlyError(
                f"Bitget Spot order request failed with HTTP status {exc.code}"
            ) from None
        except (URLError, TimeoutError, OSError) as exc:
            raise BitgetReadOnlyError(
                f"Bitget Spot order request could not complete ({type(exc).__name__})"
            ) from None
        payload = _json_payload(raw)
        if not isinstance(payload, dict) or payload.get("code") != "00000":
            code = payload.get("code") if isinstance(payload, dict) else "unknown"
            raise BitgetReadOnlyError(f"Bitget rejected the request (code {code!r})")
        return payload

    def _require_trade_read_scope(self) -> None:
        """Require the separate read/write UTA trade key, never a management key."""
        if self._trade_scope_verified:
            return
        payload = self.fetch_account_info()
        data = payload.get("data")
        permissions = data.get("permissions") if isinstance(data, dict) else None
        if (
            not isinstance(data, dict)
            or data.get("permType") != "read-and-write"
            or not isinstance(permissions, list)
            or set(permissions) != {"uta_trade"}
            or not isinstance(data.get("ips"), str)
            or not data.get("ips", "").strip()
        ):
            raise BitgetReadOnlyError(
                "Bitget UTA trade read permission requires a separate trade-only read/write key"
            )

    @staticmethod
    def _validate_trade_list(payload: dict[str, object], name: str) -> None:
        data = payload.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("list"), list):
            raise BitgetReadOnlyError(f"Bitget returned an unexpected {name} response")

    @staticmethod
    def _validated_symbol(symbol: str) -> str:
        if not isinstance(symbol, str) or not re.fullmatch(r"[A-Z0-9]{5,20}", symbol.upper()):
            raise ValueError("symbol must be an uppercase spot pair such as BTCUSDT")
        return symbol.upper()

    @staticmethod
    def _validate_time_window(start_time_ms: int, end_time_ms: int) -> None:
        if (
            isinstance(start_time_ms, bool)
            or isinstance(end_time_ms, bool)
            or not isinstance(start_time_ms, int)
            or not isinstance(end_time_ms, int)
            or start_time_ms <= 0
            or end_time_ms <= start_time_ms
            or end_time_ms - start_time_ms > 30 * 24 * 60 * 60 * 1000
        ):
            raise ValueError("time range must be positive and no longer than 30 days")

    def _get(
        self,
        path: str,
        *,
        params: Sequence[tuple[str, str]] = (),
    ) -> dict[str, object]:
        return self._request("GET", path, params=params)



# Backwards-compatible import name. New code should use BitgetUTAClient.
BitgetUTAReadOnlyClient = BitgetUTAClient
