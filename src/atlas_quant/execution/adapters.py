"""Host-injected, provider-neutral broker adapter contract."""
from __future__ import annotations

from typing import Protocol

from atlas_quant.execution.contracts import BrokerFill, BrokerOrderReceipt, ExecutionRequest


class BrokerAdapter(Protocol):
    """A venue adapter implemented and configured by the trusted application host.

    Implementations must honour client_order_id as an idempotency key, normalize
    all timestamps to timezone-aware datetimes, and never expose withdrawal or
    transfer operations through this interface.
    """

    provider: str
    account_connection_id: str | None

    def submit_order(
        self,
        request: ExecutionRequest,
        *,
        client_order_id: str,
    ) -> BrokerOrderReceipt:
        """Submit one spot order using the stable Atlas client order ID."""
        ...

    def fetch_order(self, *, client_order_id: str, symbol: str) -> BrokerOrderReceipt:
        """Return the venue's current state for an already-submitted order."""
        ...

    def cancel_order(self, *, client_order_id: str, symbol: str) -> BrokerOrderReceipt:
        """Cancel the unfilled remainder of an existing order."""
        ...

    def fetch_fills(
        self,
        *,
        client_order_id: str,
        venue_order_id: str,
        symbol: str,
    ) -> tuple[BrokerFill, ...]:
        """Return every provider fill for this order, preserving fees and fill IDs."""
        ...
