"""Quidax account and market read client.

This client exposes only HTTP GET operations. Quidax's public API-key guide
currently describes merchant-account key creation but does not document a
permission-introspection endpoint. Therefore this client cannot prove that a
Bearer token is read-only; use a separately controlled key with withdrawals
disabled and IP restrictions where available. No order, transfer, deposit,
wallet-address creation, or withdrawal methods are implemented.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


_BASE_URL = "https://openapi.quidax.io/exchange-open-api/api/v1"
_MARKET = re.compile(r"^[a-z0-9]{3,24}$")
_CURRENCY = re.compile(r"^[a-z0-9]{2,12}$")
_ORDER_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_ORDER_STATES = frozenset({
    "done",
    "wait",
    "cancel",
    "partial_active",
    "pending_cancel",
    "expired",
    "partially_filled_before_cancelled",
})


class QuidaxReadOnlyError(RuntimeError):
    """A safe, secret-free error from a Quidax GET request."""


def _urlopen_bytes(request: Request, timeout: float) -> bytes:
    with urlopen(request, timeout=timeout) as response:
        return response.read()


def _json_payload(raw: bytes) -> object:
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise QuidaxReadOnlyError("Quidax returned a non-JSON response") from None


def _market(value: str) -> str:
    if not isinstance(value, str) or not _MARKET.fullmatch(value.lower()):
        raise ValueError("market must be a lowercase alphanumeric Quidax market id")
    return value.lower()


def _currency(value: str) -> str:
    if not isinstance(value, str) or not _CURRENCY.fullmatch(value.lower()):
        raise ValueError("currency must be a lowercase alphanumeric asset code")
    return value.lower()


def _order_id(value: str) -> str:
    if (
        not isinstance(value, str)
        or value in {".", ".."}
        or not _ORDER_ID.fullmatch(value)
    ):
        raise ValueError("order_id must be a non-empty venue identifier")
    return value


class QuidaxReadOnlyClient:
    """Quidax market/account reader; all methods issue HTTP GET requests only."""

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

    @classmethod
    def from_environment(cls, *, timeout: float = 15.0) -> "QuidaxReadOnlyClient":
        """Load the token from QUIDAX_API_KEY without printing or persisting it."""
        api_key = os.environ.get("QUIDAX_API_KEY", "")
        if not api_key.strip():
            raise ValueError("QUIDAX_API_KEY is not configured in the host environment")
        return cls(api_key, timeout=timeout)

    def __repr__(self) -> str:
        return f"QuidaxReadOnlyClient(timeout={self._timeout!r}, mode='GET-only')"

    def fetch_markets(self) -> dict[str, object] | list[object]:
        """Read public market metadata from GET /markets."""
        payload = self._get("/markets", authenticated=False)
        if not isinstance(payload, (dict, list)):
            raise QuidaxReadOnlyError("Quidax returned an unexpected markets response")
        return payload

    def fetch_market_tickers(self) -> dict[str, object] | list[object]:
        """Read public tickers from GET /markets/tickers."""
        payload = self._get("/markets/tickers", authenticated=False)
        if not isinstance(payload, (dict, list)):
            raise QuidaxReadOnlyError("Quidax returned an unexpected market-tickers response")
        return payload

    def fetch_wallets(self) -> list[dict[str, object]]:
        """Read wallets for the authenticated main account (user_id=me)."""
        payload = self._get("/users/me/wallets", authenticated=True)
        data = self._data(payload, field="wallets")
        if not isinstance(data, list) or any(not isinstance(item, dict) for item in data):
            raise QuidaxReadOnlyError("Quidax returned an unexpected wallets response")
        return data

    def fetch_wallet(self, currency: str) -> dict[str, object]:
        """Read one account wallet. Balance fields are returned without inference."""
        ticker = _currency(currency)
        payload = self._get(f"/users/me/wallets/{ticker}", authenticated=True)
        data = self._data(payload, field="wallet")
        if not isinstance(data, dict):
            raise QuidaxReadOnlyError("Quidax returned an unexpected wallet response")
        return data

    def fetch_orders_page(
        self,
        market: str,
        *,
        state: str = "wait",
        order_by: str = "desc",
    ) -> dict[str, object] | list[object]:
        """Read one market/state order collection from Quidax.

        Quidax documents pagination for this endpoint. This method returns the
        provider response unchanged; callers must follow its pagination fields
        before treating the order set as complete.
        """
        ticker = _market(market)
        if state not in _ORDER_STATES:
            raise ValueError("state must be a documented Quidax order state")
        if order_by not in {"asc", "desc"}:
            raise ValueError("order_by must be asc or desc")
        payload = self._get(
            "/users/me/orders",
            authenticated=True,
            params={"market": ticker, "state": state, "order_by": order_by},
        )
        if not isinstance(payload, (dict, list)):
            raise QuidaxReadOnlyError("Quidax returned an unexpected orders response")
        return payload

    def fetch_order(self, order_id: str) -> dict[str, object]:
        """Read one venue order by Quidax's venue-assigned order ID."""
        identifier = _order_id(order_id)
        payload = self._get(f"/users/me/orders/{identifier}", authenticated=True)
        data = self._data(payload, field="order")
        if not isinstance(data, dict):
            raise QuidaxReadOnlyError("Quidax returned an unexpected order response")
        return data

    @staticmethod
    def _data(payload: object, *, field: str) -> object:
        if not isinstance(payload, dict):
            raise QuidaxReadOnlyError(f"Quidax returned an invalid {field} response")
        if payload.get("status") not in {None, "success"}:
            # Do not forward arbitrary provider messages that could contain
            # account identifiers or other private response content.
            raise QuidaxReadOnlyError(f"Quidax rejected the {field} read request")
        if "data" not in payload:
            raise QuidaxReadOnlyError(f"Quidax {field} response omitted data")
        return payload["data"]

    def _get(
        self,
        path: str,
        *,
        authenticated: bool,
        params: dict[str, str] | None = None,
    ) -> object:
        allowed = {
            "/markets",
            "/markets/tickers",
            "/users/me/wallets",
        }
        if path not in allowed and not re.fullmatch(
            r"/users/me/wallets/[a-z0-9]{2,12}", path
        ) and not re.fullmatch(r"/users/me/orders/[A-Za-z0-9._:-]{1,128}", path):
            if path != "/users/me/orders":
                raise ValueError("unsupported Quidax read-only path")
        if authenticated is False and path not in {"/markets", "/markets/tickers"}:
            raise ValueError("private Quidax paths require authentication")
        if authenticated is True and path in {"/markets", "/markets/tickers"}:
            raise ValueError("public Quidax paths do not accept account authentication")

        query = urlencode(sorted((params or {}).items()))
        url = f"{_BASE_URL}{path}" + (f"?{query}" if query else "")
        headers = {
            "Accept": "application/json",
            "User-Agent": "atlas-quant/0.1.0",
        }
        if authenticated:
            headers["Authorization"] = f"Bearer {self._api_key}"
        request = Request(url, headers=headers, method="GET")
        try:
            raw = self._transport(request, self._timeout)
        except HTTPError as exc:
            raise QuidaxReadOnlyError(
                f"Quidax GET request failed with HTTP status {exc.code}"
            ) from None
        except (URLError, TimeoutError, OSError) as exc:
            raise QuidaxReadOnlyError(
                f"Quidax GET request could not complete ({type(exc).__name__})"
            ) from None
        return _json_payload(raw)
