"""Transactional SQLite ledger for Atlas paper trading.

The ledger applies simulated fills atomically, prevents duplicate fill
application, and maintains an append-only hash-chained audit history.
It has no broker, exchange-private API, or live-order functionality.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from typing import Any

from atlas_quant.compliance.policy import ReviewStatus, Side, TradeProposal, TransactionKind
from atlas_quant.data.corporate_actions import (
    CashDividend,
    StockSplit,
    UnsupportedCorporateAction,
)
from atlas_quant.models import AssetClass
from atlas_quant.paper.pretrade import PreTradeDecision, order_intent_fingerprint
from atlas_quant.paper.contracts import (
    AuditEvent,
    CashBalance,
    DividendReceivable,
    OrderIntent,
    PaperFill,
    PaperOrder,
    PaperOrderStatus,
    PortfolioSnapshot,
    Position,
)


class LedgerError(RuntimeError):
    """Base class for paper-ledger failures."""


class AccountNotFoundError(LedgerError):
    """Raised when an account identifier is not present in the local ledger."""


class InsufficientCashError(LedgerError):
    """Raised when a simulated buy cannot be funded with available quote cash."""


class InsufficientPositionError(LedgerError):
    """Raised when a simulated sell exceeds the owned position."""


class LedgerIntegrityError(LedgerError):
    """Raised when persisted records conflict with immutable ledger history."""


def _require_text(value: str, field_name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must not be empty")
    if any(character.isspace() for character in value):
        raise ValueError(f"{field_name} must not contain whitespace")


def _require_currency(value: str, field_name: str) -> None:
    if not isinstance(value, str) or not value or value != value.upper():
        raise ValueError(f"{field_name} must be an uppercase currency or asset code")
    if not value.isalnum() or not 2 <= len(value) <= 12:
        raise ValueError(f"{field_name} must be an uppercase currency or asset code")


def _require_amount(value: Decimal, field_name: str, *, allow_zero: bool = True) -> None:
    if not isinstance(value, Decimal):
        raise TypeError(f"{field_name} must use Decimal")
    if not value.is_finite():
        raise ValueError(f"{field_name} must be finite")
    if value < 0 or (not allow_zero and value == 0):
        qualifier = "non-negative" if allow_zero else "positive"
        raise ValueError(f"{field_name} must be {qualifier}")


def _utc(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError(f"{field_name} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(UTC)


def _json_dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _timestamp_text(value: datetime) -> str:
    return _utc(value, "timestamp").isoformat()


def _order_payload(order: PaperOrder) -> dict[str, Any]:
    intent = order.intent
    proposal = intent.proposal
    return {
        "order_id": order.order_id,
        "intent": {
            "intent_id": intent.intent_id,
            "proposal": {
                "instrument_id": proposal.instrument_id,
                "asset_class": proposal.asset_class.value,
                "side": proposal.side.value,
                "transaction_kind": proposal.transaction_kind.value,
                "cash_funded": proposal.cash_funded,
                "borrowed_funds": proposal.borrowed_funds,
                "leverage": proposal.leverage,
                "interest_or_swap_charge": proposal.interest_or_swap_charge,
                "short_selling": proposal.short_selling,
                "ownership_confirmed": proposal.ownership_confirmed,
                "possession_confirmed": proposal.possession_confirmed,
                "same_session_settlement": proposal.same_session_settlement,
                "fx_sarf_review_confirmed": proposal.fx_sarf_review_confirmed,
            },
            "quantity": str(intent.quantity),
            "quote_currency": intent.quote_currency,
            "strategy_id": intent.strategy_id,
            "strategy_version": intent.strategy_version,
            "proposed_at": _timestamp_text(intent.proposed_at),
            "reference_price": (
                str(intent.reference_price) if intent.reference_price is not None else None
            ),
            "signal_id": intent.signal_id,
        },
        "status": order.status.value,
        "submitted_at": _timestamp_text(order.submitted_at),
        "updated_at": _timestamp_text(order.updated_at),
        "filled_quantity": str(order.filled_quantity),
        "average_fill_price": (
            str(order.average_fill_price)
            if order.average_fill_price is not None
            else None
        ),
        "rejection_code": order.rejection_code,
    }


def _order_from_payload(payload_json: str) -> PaperOrder:
    try:
        payload = json.loads(payload_json)
        intent_data = payload["intent"]
        proposal_data = intent_data["proposal"]
        proposal = TradeProposal(
            instrument_id=proposal_data["instrument_id"],
            asset_class=AssetClass(proposal_data["asset_class"]),
            side=Side(proposal_data["side"]),
            transaction_kind=TransactionKind(proposal_data["transaction_kind"]),
            cash_funded=proposal_data["cash_funded"],
            borrowed_funds=proposal_data["borrowed_funds"],
            leverage=proposal_data["leverage"],
            interest_or_swap_charge=proposal_data["interest_or_swap_charge"],
            short_selling=proposal_data["short_selling"],
            ownership_confirmed=proposal_data["ownership_confirmed"],
            possession_confirmed=proposal_data["possession_confirmed"],
            same_session_settlement=proposal_data["same_session_settlement"],
            fx_sarf_review_confirmed=proposal_data["fx_sarf_review_confirmed"],
        )
        intent = OrderIntent(
            intent_id=intent_data["intent_id"],
            proposal=proposal,
            quantity=Decimal(intent_data["quantity"]),
            quote_currency=intent_data["quote_currency"],
            strategy_id=intent_data["strategy_id"],
            strategy_version=intent_data["strategy_version"],
            proposed_at=datetime.fromisoformat(intent_data["proposed_at"]),
            reference_price=(
                Decimal(intent_data["reference_price"])
                if intent_data["reference_price"] is not None
                else None
            ),
            signal_id=intent_data["signal_id"],
        )
        return PaperOrder(
            order_id=payload["order_id"],
            intent=intent,
            status=PaperOrderStatus(payload["status"]),
            submitted_at=datetime.fromisoformat(payload["submitted_at"]),
            updated_at=datetime.fromisoformat(payload["updated_at"]),
            filled_quantity=Decimal(payload["filled_quantity"]),
            average_fill_price=(
                Decimal(payload["average_fill_price"])
                if payload["average_fill_price"] is not None
                else None
            ),
            rejection_code=payload["rejection_code"],
        )
    except (KeyError, TypeError, ValueError, ArithmeticError, json.JSONDecodeError) as exc:
        raise LedgerIntegrityError("stored paper order is invalid or unreadable") from exc


def _fill_payload(fill: PaperFill) -> dict[str, str]:
    return {
        "fill_id": fill.fill_id,
        "order_id": fill.order_id,
        "intent_id": fill.intent_id,
        "instrument_id": fill.instrument_id,
        "side": fill.side.value,
        "quantity": str(fill.quantity),
        "price": str(fill.price),
        "quote_currency": fill.quote_currency,
        "fee_amount": str(fill.fee_amount),
        "fee_currency": fill.fee_currency,
        "slippage_bps": str(fill.slippage_bps),
        "filled_at": _timestamp_text(fill.filled_at),
    }


def _fill_from_payload(payload_json: str) -> PaperFill:
    try:
        payload = json.loads(payload_json)
        return PaperFill(
            fill_id=payload["fill_id"],
            order_id=payload["order_id"],
            intent_id=payload["intent_id"],
            instrument_id=payload["instrument_id"],
            side=Side(payload["side"]),
            quantity=Decimal(payload["quantity"]),
            price=Decimal(payload["price"]),
            quote_currency=payload["quote_currency"],
            fee_amount=Decimal(payload["fee_amount"]),
            fee_currency=payload["fee_currency"],
            slippage_bps=Decimal(payload["slippage_bps"]),
            filled_at=datetime.fromisoformat(payload["filled_at"]),
        )
    except (KeyError, TypeError, ValueError, ArithmeticError, json.JSONDecodeError) as exc:
        raise LedgerIntegrityError("stored paper fill is invalid or unreadable") from exc


def _corporate_action_payload(event: StockSplit | CashDividend) -> dict[str, str]:
    payload = {
        "action_type": event.action_type,
        "event_id": event.event_id,
        "instrument_id": event.instrument_id,
        "ex_date": event.ex_date.isoformat(),
        "source": event.source,
        "source_revision": event.source_revision,
    }
    if isinstance(event, StockSplit):
        payload["new_shares_per_old_share"] = str(event.new_shares_per_old_share)
    else:
        payload.update({
            "payment_date": event.payment_date.isoformat(),
            "gross_amount_per_share": str(event.gross_amount_per_share),
            "currency": event.currency,
            "declaration_date": (
                event.declaration_date.isoformat() if event.declaration_date else ""
            ),
            "record_date": event.record_date.isoformat() if event.record_date else "",
        })
    return payload


def _dividend_receivable_payload(receivable: DividendReceivable) -> dict[str, str]:
    return {
        "source": receivable.source,
        "event_id": receivable.event_id,
        "instrument_id": receivable.instrument_id,
        "ex_date": receivable.ex_date.isoformat(),
        "payment_date": receivable.payment_date.isoformat(),
        "entitled_quantity": str(receivable.entitled_quantity),
        "gross_amount_per_share": str(receivable.gross_amount_per_share),
        "amount": str(receivable.amount),
        "currency": receivable.currency,
        "accrued_at": _timestamp_text(receivable.accrued_at),
    }


def _dividend_receivable_from_payload(payload_json: str) -> DividendReceivable:
    try:
        payload = json.loads(payload_json)
        return DividendReceivable(
            source=payload["source"],
            event_id=payload["event_id"],
            instrument_id=payload["instrument_id"],
            ex_date=date.fromisoformat(payload["ex_date"]),
            payment_date=date.fromisoformat(payload["payment_date"]),
            entitled_quantity=Decimal(payload["entitled_quantity"]),
            gross_amount_per_share=Decimal(payload["gross_amount_per_share"]),
            amount=Decimal(payload["amount"]),
            currency=payload["currency"],
            accrued_at=datetime.fromisoformat(payload["accrued_at"]),
        )
    except (KeyError, TypeError, ValueError, ArithmeticError, json.JSONDecodeError) as exc:
        raise LedgerIntegrityError(
            "stored dividend receivable is invalid or unreadable"
        ) from exc


class PaperLedger:
    """A local, file-backed paper ledger with atomic and idempotent fill processing."""

    _ORDER_TRANSITIONS = {
        PaperOrderStatus.PENDING_REVIEW: {
            PaperOrderStatus.ACCEPTED,
            PaperOrderStatus.REJECTED,
            PaperOrderStatus.CANCELLED,
        },
        PaperOrderStatus.ACCEPTED: {PaperOrderStatus.CANCELLED},
        PaperOrderStatus.PARTIALLY_FILLED: {PaperOrderStatus.CANCELLED},
        PaperOrderStatus.REJECTED: set(),
        PaperOrderStatus.FILLED: set(),
        PaperOrderStatus.CANCELLED: set(),
    }

    def __init__(self, database_path: str | Path) -> None:
        raw_path = str(database_path)
        if raw_path == ":memory:":
            raise ValueError("PaperLedger requires a file-backed database")
        self.database_path = Path(database_path).expanduser()
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            str(self.database_path), timeout=15.0, isolation_level=None
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 15000")
        return connection

    @contextmanager
    def _reader(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self) -> None:
        connection = self._connect()
        try:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS accounts (
                    account_id TEXT PRIMARY KEY,
                    base_currency TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS cash_balances (
                    account_id TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    settled_amount TEXT NOT NULL,
                    reserved_amount TEXT NOT NULL,
                    PRIMARY KEY (account_id, currency),
                    FOREIGN KEY (account_id) REFERENCES accounts(account_id)
                        ON DELETE RESTRICT
                );

                CREATE TABLE IF NOT EXISTS cash_reservations (
                    account_id TEXT NOT NULL,
                    order_id TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    original_amount TEXT NOT NULL,
                    remaining_amount TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (account_id, order_id),
                    FOREIGN KEY (account_id) REFERENCES accounts(account_id)
                        ON DELETE RESTRICT
                );

                CREATE TABLE IF NOT EXISTS positions (
                    account_id TEXT NOT NULL,
                    instrument_id TEXT NOT NULL,
                    asset_class TEXT NOT NULL,
                    quantity TEXT NOT NULL,
                    average_entry_price TEXT NOT NULL,
                    cost_basis TEXT,
                    mark_price TEXT NOT NULL,
                    quote_currency TEXT NOT NULL,
                    marked_at TEXT NOT NULL,
                    PRIMARY KEY (account_id, instrument_id),
                    FOREIGN KEY (account_id) REFERENCES accounts(account_id)
                        ON DELETE RESTRICT
                );

                CREATE TABLE IF NOT EXISTS realized_pnl (
                    account_id TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    PRIMARY KEY (account_id, currency),
                    FOREIGN KEY (account_id) REFERENCES accounts(account_id)
                        ON DELETE RESTRICT
                );


                CREATE TABLE IF NOT EXISTS corporate_actions (
                    account_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    applied_at TEXT NOT NULL,
                    PRIMARY KEY (account_id, source, event_id),
                    FOREIGN KEY (account_id) REFERENCES accounts(account_id)
                        ON DELETE RESTRICT
                );

                CREATE TABLE IF NOT EXISTS dividend_receivables (
                    account_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY (account_id, source, event_id),
                    FOREIGN KEY (account_id, source, event_id)
                        REFERENCES corporate_actions(account_id, source, event_id)
                        ON DELETE RESTRICT
                );

                CREATE TABLE IF NOT EXISTS dividend_payments (
                    account_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY (account_id, source, event_id),
                    FOREIGN KEY (account_id, source, event_id)
                        REFERENCES dividend_receivables(account_id, source, event_id)
                        ON DELETE RESTRICT
                );

                CREATE TABLE IF NOT EXISTS orders (
                    account_id TEXT NOT NULL,
                    order_id TEXT NOT NULL,
                    intent_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY (account_id, order_id),
                    FOREIGN KEY (account_id) REFERENCES accounts(account_id)
                        ON DELETE RESTRICT
                );

                CREATE UNIQUE INDEX IF NOT EXISTS orders_unique_intent
                ON orders(account_id, intent_id);

                CREATE TABLE IF NOT EXISTS pretrade_decisions (
                    account_id TEXT NOT NULL,
                    decision_id TEXT NOT NULL,
                    order_id TEXT NOT NULL,
                    intent_id TEXT NOT NULL,
                    allowed INTEGER NOT NULL,
                    evaluated_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY (account_id, decision_id),
                    UNIQUE (account_id, order_id),
                    FOREIGN KEY (account_id, order_id)
                        REFERENCES orders(account_id, order_id)
                        ON DELETE RESTRICT
                );

                CREATE TABLE IF NOT EXISTS fills (
                    account_id TEXT NOT NULL,
                    fill_id TEXT NOT NULL,
                    order_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY (account_id, fill_id),
                    FOREIGN KEY (account_id, order_id)
                        REFERENCES orders(account_id, order_id)
                        ON DELETE RESTRICT
                );

                CREATE TABLE IF NOT EXISTS audit_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    aggregate_type TEXT NOT NULL,
                    aggregate_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    source TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    schema_version TEXT NOT NULL,
                    previous_hash TEXT NOT NULL,
                    event_hash TEXT NOT NULL,
                    UNIQUE (account_id, event_id),
                    FOREIGN KEY (account_id) REFERENCES accounts(account_id)
                        ON DELETE RESTRICT
                );

                CREATE TRIGGER IF NOT EXISTS pretrade_decisions_no_update
                BEFORE UPDATE ON pretrade_decisions
                BEGIN
                    SELECT RAISE(ABORT, 'pre-trade decisions are append-only');
                END;

                CREATE TRIGGER IF NOT EXISTS pretrade_decisions_no_delete
                BEFORE DELETE ON pretrade_decisions
                BEGIN
                    SELECT RAISE(ABORT, 'pre-trade decisions are append-only');
                END;

                CREATE TRIGGER IF NOT EXISTS fills_no_update
                BEFORE UPDATE ON fills
                BEGIN
                    SELECT RAISE(ABORT, 'paper fills are append-only');
                END;

                CREATE TRIGGER IF NOT EXISTS fills_no_delete
                BEFORE DELETE ON fills
                BEGIN
                    SELECT RAISE(ABORT, 'paper fills are append-only');
                END;


                CREATE TRIGGER IF NOT EXISTS corporate_actions_no_update
                BEFORE UPDATE ON corporate_actions
                BEGIN
                    SELECT RAISE(ABORT, 'corporate actions are append-only');
                END;

                CREATE TRIGGER IF NOT EXISTS corporate_actions_no_delete
                BEFORE DELETE ON corporate_actions
                BEGIN
                    SELECT RAISE(ABORT, 'corporate actions are append-only');
                END;

                CREATE TRIGGER IF NOT EXISTS dividend_receivables_no_update
                BEFORE UPDATE ON dividend_receivables
                BEGIN
                    SELECT RAISE(ABORT, 'dividend receivables are append-only');
                END;

                CREATE TRIGGER IF NOT EXISTS dividend_receivables_no_delete
                BEFORE DELETE ON dividend_receivables
                BEGIN
                    SELECT RAISE(ABORT, 'dividend receivables are append-only');
                END;

                CREATE TRIGGER IF NOT EXISTS dividend_payments_no_update
                BEFORE UPDATE ON dividend_payments
                BEGIN
                    SELECT RAISE(ABORT, 'dividend payments are append-only');
                END;

                CREATE TRIGGER IF NOT EXISTS dividend_payments_no_delete
                BEFORE DELETE ON dividend_payments
                BEGIN
                    SELECT RAISE(ABORT, 'dividend payments are append-only');
                END;

                CREATE TRIGGER IF NOT EXISTS audit_events_no_update
                BEFORE UPDATE ON audit_events
                BEGIN
                    SELECT RAISE(ABORT, 'audit events are append-only');
                END;

                CREATE TRIGGER IF NOT EXISTS audit_events_no_delete
                BEFORE DELETE ON audit_events
                BEGIN
                    SELECT RAISE(ABORT, 'audit events are append-only');
                END;
                """
            )
            position_columns = {
                row["name"] for row in connection.execute("PRAGMA table_info(positions)")
            }
            if "cost_basis" not in position_columns:
                connection.execute("ALTER TABLE positions ADD COLUMN cost_basis TEXT")
            legacy_positions = connection.execute(
                """
                SELECT account_id, instrument_id, quantity, average_entry_price
                FROM positions WHERE cost_basis IS NULL
                """
            ).fetchall()
            for row in legacy_positions:
                basis = Decimal(row["quantity"]) * Decimal(row["average_entry_price"])
                connection.execute(
                    """
                    UPDATE positions SET cost_basis = ?
                    WHERE account_id = ? AND instrument_id = ?
                    """,
                    (str(basis), row["account_id"], row["instrument_id"]),
                )
        finally:
            connection.close()

    @staticmethod
    def _require_account(connection: sqlite3.Connection, account_id: str) -> sqlite3.Row:
        _require_text(account_id, "account_id")
        row = connection.execute(
            "SELECT account_id, base_currency FROM accounts WHERE account_id = ?",
            (account_id,),
        ).fetchone()
        if row is None:
            raise AccountNotFoundError(f"paper account not found: {account_id}")
        return row

    def create_account(
        self,
        account_id: str,
        *,
        base_currency: str,
        opening_cash: Mapping[str, Decimal],
        created_at: datetime,
    ) -> bool:
        """Create an account; return False when the exact opening request already exists."""
        _require_text(account_id, "account_id")
        _require_currency(base_currency, "base_currency")
        created = _utc(created_at, "created_at")
        if not isinstance(opening_cash, Mapping) or not opening_cash:
            raise ValueError("opening_cash must contain at least one currency balance")

        normalized: dict[str, Decimal] = {}
        for currency, amount in opening_cash.items():
            _require_currency(currency, "opening_cash currency")
            _require_amount(amount, f"opening_cash[{currency}]")
            if currency in normalized:
                raise ValueError(f"duplicate opening currency: {currency}")
            normalized[currency] = amount
        if base_currency not in normalized:
            raise ValueError("opening_cash must include the account base currency")

        with self._transaction() as connection:
            existing = connection.execute(
                "SELECT base_currency FROM accounts WHERE account_id = ?",
                (account_id,),
            ).fetchone()
            if existing is not None:
                current_rows = connection.execute(
                    """
                    SELECT currency, settled_amount, reserved_amount
                    FROM cash_balances WHERE account_id = ?
                    """,
                    (account_id,),
                ).fetchall()
                current = {
                    row["currency"]: (
                        Decimal(row["settled_amount"]),
                        Decimal(row["reserved_amount"]),
                    )
                    for row in current_rows
                }
                expected = {currency: (amount, Decimal("0")) for currency, amount in normalized.items()}
                if (
                    existing["base_currency"] == base_currency
                    and current == expected
                ):
                    return False
                raise LedgerIntegrityError("account_id already exists with different opening state")

            connection.execute(
                "INSERT INTO accounts(account_id, base_currency, created_at) VALUES (?, ?, ?)",
                (account_id, base_currency, created.isoformat()),
            )
            for currency, amount in sorted(normalized.items()):
                connection.execute(
                    """
                    INSERT INTO cash_balances(
                        account_id, currency, settled_amount, reserved_amount
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (account_id, currency, str(amount), "0"),
                )

            payload = {
                "account_id": account_id,
                "base_currency": base_currency,
                "opening_cash": {key: str(value) for key, value in sorted(normalized.items())},
            }
            event_id = f"account-created-{sha256(account_id.encode()).hexdigest()[:16]}"
            self._append_event(
                connection,
                account_id,
                AuditEvent(
                    event_id=event_id,
                    aggregate_type="paper_account",
                    aggregate_id=account_id,
                    event_type="account_created",
                    occurred_at=created,
                    actor="atlas-paper-ledger",
                    source="paper-ledger",
                    payload_json=_json_dumps(payload),
                ),
            )
        return True

    def reserve_cash(
        self,
        account_id: str,
        order_id: str,
        *,
        currency: str,
        amount: Decimal,
        reserved_at: datetime,
    ) -> bool:
        """Reserve settled quote cash for one buy order without moving the cash balance."""
        _require_text(order_id, "order_id")
        _require_currency(currency, "currency")
        _require_amount(amount, "amount", allow_zero=False)
        reserved = _utc(reserved_at, "reserved_at")

        with self._transaction() as connection:
            self._require_account(connection, account_id)
            order_row = connection.execute(
                "SELECT payload_json FROM orders WHERE account_id = ? AND order_id = ?",
                (account_id, order_id),
            ).fetchone()
            if order_row is None:
                raise LedgerError("cash can only be reserved for a recorded paper order")
            order = _order_from_payload(order_row["payload_json"])
            if order.intent.proposal.side is not Side.BUY:
                raise LedgerError("cash reservations are only valid for buy orders")
            if order.intent.quote_currency != currency:
                raise LedgerIntegrityError("reservation currency does not match the order quote currency")
            if order.status not in {
                PaperOrderStatus.PENDING_REVIEW,
                PaperOrderStatus.ACCEPTED,
                PaperOrderStatus.PARTIALLY_FILLED,
            }:
                raise LedgerError("cash cannot be reserved for a terminal order")
            gate_row = connection.execute(
                "SELECT allowed FROM pretrade_decisions WHERE account_id = ? AND order_id = ?",
                (account_id, order_id),
            ).fetchone()
            if gate_row is None or not bool(gate_row["allowed"]):
                raise LedgerError("cash can only be reserved after an allowed pre-trade decision")
            if reserved < order.submitted_at or reserved < order.updated_at:
                raise LedgerError("cash reservation timestamp cannot precede the order")

            existing = connection.execute(
                """
                SELECT currency, original_amount, remaining_amount, status
                FROM cash_reservations WHERE account_id = ? AND order_id = ?
                """,
                (account_id, order_id),
            ).fetchone()
            if existing is not None:
                if (
                    existing["currency"] == currency
                    and Decimal(existing["original_amount"]) == amount
                    and existing["status"] == "active"
                ):
                    return False
                raise LedgerIntegrityError("order already has a conflicting cash reservation")

            cash_row = connection.execute(
                """
                SELECT settled_amount, reserved_amount FROM cash_balances
                WHERE account_id = ? AND currency = ?
                """,
                (account_id, currency),
            ).fetchone()
            if cash_row is None:
                raise InsufficientCashError(f"no {currency} cash balance exists for this paper account")
            cash = CashBalance(
                currency,
                Decimal(cash_row["settled_amount"]),
                Decimal(cash_row["reserved_amount"]),
            )
            if amount > cash.available_amount:
                raise InsufficientCashError(
                    f"available {currency} cash is insufficient for this order reservation"
                )

            connection.execute(
                """
                UPDATE cash_balances SET reserved_amount = ?
                WHERE account_id = ? AND currency = ?
                """,
                (str(cash.reserved_amount + amount), account_id, currency),
            )
            connection.execute(
                """
                INSERT INTO cash_reservations(
                    account_id, order_id, currency, original_amount,
                    remaining_amount, status, created_at
                ) VALUES (?, ?, ?, ?, ?, 'active', ?)
                """,
                (account_id, order_id, currency, str(amount), str(amount), reserved.isoformat()),
            )
            self._append_event(
                connection,
                account_id,
                AuditEvent(
                    event_id=f"cash-reserved-{sha256(f'{account_id}:{order_id}'.encode()).hexdigest()[:20]}",
                    aggregate_type="cash_reservation",
                    aggregate_id=order_id,
                    event_type="cash_reserved",
                    occurred_at=reserved,
                    actor="atlas-paper-ledger",
                    source="paper-ledger",
                    payload_json=_json_dumps({
                        "order_id": order_id,
                        "currency": currency,
                        "amount": str(amount),
                    }),
                ),
            )
        return True

    def release_cash_reservation(
        self,
        account_id: str,
        order_id: str,
        *,
        released_at: datetime,
    ) -> bool:
        """Release any unconsumed reservation; repeated release is a no-op."""
        _require_text(order_id, "order_id")
        released = _utc(released_at, "released_at")
        with self._transaction() as connection:
            self._require_account(connection, account_id)
            order_row = connection.execute(
                "SELECT payload_json FROM orders WHERE account_id = ? AND order_id = ?",
                (account_id, order_id),
            ).fetchone()
            if order_row is None:
                raise LedgerError("cash reservation release requires a recorded paper order")
            order = _order_from_payload(order_row["payload_json"])
            if order.status not in {
                PaperOrderStatus.CANCELLED,
                PaperOrderStatus.FILLED,
                PaperOrderStatus.REJECTED,
            }:
                raise LedgerError("cash can only be released after an order becomes terminal")
            if released < order.updated_at:
                raise LedgerError("cash reservation release cannot precede the terminal order state")
            return self._release_cash_reservation(
                connection, account_id, order_id, released_at=released,
                event_suffix="released",
            )

    def _release_cash_reservation(
        self,
        connection: sqlite3.Connection,
        account_id: str,
        order_id: str,
        *,
        released_at: datetime,
        event_suffix: str,
    ) -> bool:
        row = connection.execute(
            """
            SELECT currency, remaining_amount, status FROM cash_reservations
            WHERE account_id = ? AND order_id = ?
            """,
            (account_id, order_id),
        ).fetchone()
        if row is None or row["status"] != "active":
            return False
        remaining = Decimal(row["remaining_amount"])
        currency = row["currency"]
        cash_row = connection.execute(
            """
            SELECT settled_amount, reserved_amount FROM cash_balances
            WHERE account_id = ? AND currency = ?
            """,
            (account_id, currency),
        ).fetchone()
        if cash_row is None:
            raise LedgerIntegrityError("reserved cash balance disappeared")
        cash = CashBalance(
            currency,
            Decimal(cash_row["settled_amount"]),
            Decimal(cash_row["reserved_amount"]),
        )
        if remaining > cash.reserved_amount:
            raise LedgerIntegrityError("cash reservation exceeds the stored reserved balance")
        connection.execute(
            """
            UPDATE cash_balances SET reserved_amount = ?
            WHERE account_id = ? AND currency = ?
            """,
            (str(cash.reserved_amount - remaining), account_id, currency),
        )
        connection.execute(
            """
            UPDATE cash_reservations
            SET remaining_amount = '0', status = ?
            WHERE account_id = ? AND order_id = ?
            """,
            (event_suffix, account_id, order_id),
        )
        self._append_event(
            connection,
            account_id,
            AuditEvent(
                event_id=f"cash-{event_suffix}-{sha256(f'{account_id}:{order_id}:{event_suffix}'.encode()).hexdigest()[:20]}",
                aggregate_type="cash_reservation",
                aggregate_id=order_id,
                event_type=f"cash_reservation_{event_suffix}",
                occurred_at=released_at,
                actor="atlas-paper-ledger",
                source="paper-ledger",
                payload_json=_json_dumps({
                    "order_id": order_id,
                    "currency": currency,
                    "released_amount": str(remaining),
                }),
            ),
        )
        return True

    def _consume_cash_reservation(
        self,
        connection: sqlite3.Connection,
        account_id: str,
        fill: PaperFill,
        *,
        order_complete: bool,
    ) -> None:
        row = connection.execute(
            """
            SELECT currency, remaining_amount, status FROM cash_reservations
            WHERE account_id = ? AND order_id = ?
            """,
            (account_id, fill.order_id),
        ).fetchone()
        if row is None:
            return
        if row["status"] == "consumed":
            return
        if row["status"] != "active":
            raise LedgerError("buy order cash reservation was released before the fill")
        if row["currency"] != fill.quote_currency:
            raise LedgerIntegrityError("cash reservation currency does not match the fill")
        remaining = Decimal(row["remaining_amount"])
        if fill.total_cash_debit > remaining:
            raise InsufficientCashError(
                "simulated buy fill exceeds its reserved quote-currency amount"
            )
        consumed = fill.total_cash_debit
        unneeded = remaining - consumed if order_complete else Decimal("0")
        release_total = consumed + unneeded

        cash_row = connection.execute(
            """
            SELECT settled_amount, reserved_amount FROM cash_balances
            WHERE account_id = ? AND currency = ?
            """,
            (account_id, fill.quote_currency),
        ).fetchone()
        if cash_row is None:
            raise LedgerIntegrityError("reserved cash balance disappeared before fill")
        cash = CashBalance(
            fill.quote_currency,
            Decimal(cash_row["settled_amount"]),
            Decimal(cash_row["reserved_amount"]),
        )
        if release_total > cash.reserved_amount:
            raise LedgerIntegrityError("cash reservation exceeds the stored reserved balance")
        if release_total:
            connection.execute(
                """
                UPDATE cash_balances SET reserved_amount = ?
                WHERE account_id = ? AND currency = ?
                """,
                (str(cash.reserved_amount - release_total), account_id, fill.quote_currency),
            )

        new_remaining = remaining - release_total
        status = "consumed" if new_remaining == 0 else "active"
        connection.execute(
            """
            UPDATE cash_reservations SET remaining_amount = ?, status = ?
            WHERE account_id = ? AND order_id = ?
            """,
            (str(new_remaining), status, account_id, fill.order_id),
        )
        self._append_event(
            connection,
            account_id,
            AuditEvent(
                event_id=f"cash-consumed-{sha256(f'{account_id}:{fill.fill_id}'.encode()).hexdigest()[:20]}",
                aggregate_type="cash_reservation",
                aggregate_id=fill.order_id,
                event_type="cash_reservation_consumed",
                occurred_at=fill.filled_at,
                actor="atlas-paper-ledger",
                source="paper-ledger",
                payload_json=_json_dumps({
                    "order_id": fill.order_id,
                    "fill_id": fill.fill_id,
                    "currency": fill.quote_currency,
                    "consumed_from_reserve": str(consumed),
                    "released_unused": str(unneeded),
                }),
            ),
        )

    def record_order(self, account_id: str, order: PaperOrder) -> bool:
        """Persist a submitted order or a permitted non-fill lifecycle transition."""
        if not isinstance(order, PaperOrder):
            raise TypeError("order must be a PaperOrder")
        payload_json = _json_dumps(_order_payload(order))

        with self._transaction() as connection:
            self._require_account(connection, account_id)
            existing = connection.execute(
                """
                SELECT payload_json FROM orders
                WHERE account_id = ? AND order_id = ?
                """,
                (account_id, order.order_id),
            ).fetchone()

            if existing is None:
                if order.status is not PaperOrderStatus.PENDING_REVIEW:
                    raise LedgerError("a new order must begin in pending_review status")
                prior_intent = connection.execute(
                    "SELECT order_id FROM orders WHERE account_id = ? AND intent_id = ?",
                    (account_id, order.intent.intent_id),
                ).fetchone()
                if prior_intent is not None:
                    raise LedgerIntegrityError(
                        "an order already exists for this intent_id in the account"
                    )
                connection.execute(
                    """
                    INSERT INTO orders(account_id, order_id, intent_id, status, payload_json)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        account_id,
                        order.order_id,
                        order.intent.intent_id,
                        order.status.value,
                        payload_json,
                    ),
                )
                event_type = "order_submitted"
            else:
                previous = _order_from_payload(existing["payload_json"])
                if previous == order:
                    return False
                if previous.intent != order.intent:
                    raise LedgerIntegrityError("an order's intent cannot be changed")
                if (
                    previous.filled_quantity != order.filled_quantity
                    or previous.average_fill_price != order.average_fill_price
                ):
                    raise LedgerError("fill state can only be changed by apply_fill")
                if order.status not in self._ORDER_TRANSITIONS[previous.status]:
                    raise LedgerError(
                        f"invalid order transition: {previous.status.value} -> {order.status.value}"
                    )
                if order.updated_at < previous.updated_at:
                    raise LedgerError("order transition timestamp cannot move backwards")
                if order.status in {
                    PaperOrderStatus.ACCEPTED,
                    PaperOrderStatus.REJECTED,
                }:
                    gate_row = connection.execute(
                        """
                        SELECT allowed, payload_json FROM pretrade_decisions
                        WHERE account_id = ? AND order_id = ?
                        """,
                        (account_id, order.order_id),
                    ).fetchone()
                    if gate_row is None:
                        raise LedgerError(
                            "a recorded pre-trade decision is required before order approval or rejection"
                        )
                    gate_payload = json.loads(gate_row["payload_json"])
                    gate_allowed = bool(gate_row["allowed"])
                    gate_evaluated_at = datetime.fromisoformat(
                        gate_payload["evaluated_at"]
                    )
                    if order.updated_at < gate_evaluated_at:
                        raise LedgerError(
                            "order decision timestamp cannot precede pre-trade evaluation"
                        )
                    if order.status is PaperOrderStatus.ACCEPTED and not gate_allowed:
                        raise LedgerError("a blocked pre-trade decision cannot be accepted")
                    if order.status is PaperOrderStatus.REJECTED:
                        if gate_allowed:
                            raise LedgerError("an approved pre-trade decision cannot be rejected")
                        if order.rejection_code != gate_payload.get("rejection_code"):
                            raise LedgerIntegrityError(
                                "order rejection_code must match the recorded pre-trade decision"
                            )
                connection.execute(
                    """
                    UPDATE orders SET status = ?, payload_json = ?
                    WHERE account_id = ? AND order_id = ?
                    """,
                    (order.status.value, payload_json, account_id, order.order_id),
                )
                if order.status is PaperOrderStatus.CANCELLED:
                    self._release_cash_reservation(
                        connection, account_id, order.order_id,
                        released_at=order.updated_at, event_suffix="released",
                    )
                event_type = {
                    PaperOrderStatus.ACCEPTED: "order_accepted",
                    PaperOrderStatus.REJECTED: "order_rejected",
                    PaperOrderStatus.CANCELLED: "order_cancelled",
                }[order.status]

            event_hash_id = sha256(payload_json.encode()).hexdigest()[:20]
            self._append_event(
                connection,
                account_id,
                AuditEvent(
                    event_id=f"order-state-{event_hash_id}",
                    aggregate_type="paper_order",
                    aggregate_id=order.order_id,
                    event_type=event_type,
                    occurred_at=order.updated_at,
                    actor="atlas-paper-ledger",
                    source="paper-ledger",
                    payload_json=payload_json,
                ),
            )
        return True

    def record_pretrade_decision(
        self,
        account_id: str,
        order_id: str,
        decision: PreTradeDecision,
    ) -> bool:
        """Persist the combined Shariah/risk result for a pending paper order."""
        _require_text(order_id, "order_id")
        if not isinstance(decision, PreTradeDecision):
            raise TypeError("decision must be a PreTradeDecision")
        payload_json = _json_dumps(decision.to_payload())

        with self._transaction() as connection:
            self._require_account(connection, account_id)
            order_row = connection.execute(
                """
                SELECT payload_json FROM orders
                WHERE account_id = ? AND order_id = ?
                """,
                (account_id, order_id),
            ).fetchone()
            if order_row is None:
                raise LedgerError("pre-trade decision requires a recorded pending order")
            order = _order_from_payload(order_row["payload_json"])
            if order.status is not PaperOrderStatus.PENDING_REVIEW:
                raise LedgerError("pre-trade decisions can only be recorded for pending orders")
            if decision.intent_id != order.intent.intent_id:
                raise LedgerIntegrityError("pre-trade decision intent_id does not match order")
            if decision.intent_fingerprint != order_intent_fingerprint(order.intent):
                raise LedgerIntegrityError(
                    "pre-trade decision fingerprint does not match the exact order intent"
                )
            if decision.evaluated_at < order.updated_at:
                raise LedgerError("pre-trade decision cannot precede order submission")

            if decision.compliance_decision.policy_checks_passed:
                review = decision.review
                if decision.compliance_decision.review_required and review is None:
                    raise LedgerError("Shariah approval requires stored review evidence")
                if review is not None:
                    if (
                        review.instrument_id != order.intent.proposal.instrument_id
                        or review.status is not ReviewStatus.APPROVED
                        or review.transaction_scope != "spot"
                    ):
                        raise LedgerIntegrityError(
                            "Shariah review does not match the order's exact spot instrument"
                        )
                    if not all((
                        review.reviewer.strip(),
                        review.methodology.strip(),
                        review.decision_reference.strip(),
                    )):
                        raise LedgerError("Shariah approval requires complete reviewer evidence")
                    if (
                        review.reviewed_at.tzinfo is None
                        or review.expires_at.tzinfo is None
                        or review.reviewed_at.astimezone(UTC) > decision.evaluated_at
                        or review.expires_at.astimezone(UTC) <= decision.evaluated_at
                    ):
                        raise LedgerError("Shariah review is not current at decision time")

            existing = connection.execute(
                """
                SELECT decision_id, payload_json FROM pretrade_decisions
                WHERE account_id = ? AND order_id = ?
                """,
                (account_id, order_id),
            ).fetchone()
            if existing is not None:
                if (
                    existing["decision_id"] == decision.decision_id
                    and existing["payload_json"] == payload_json
                ):
                    return False
                raise LedgerIntegrityError("a pre-trade decision is already recorded for this order")

            connection.execute(
                """
                INSERT INTO pretrade_decisions(
                    account_id, decision_id, order_id, intent_id, allowed,
                    evaluated_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    account_id,
                    decision.decision_id,
                    order_id,
                    decision.intent_id,
                    1 if decision.allowed else 0,
                    decision.evaluated_at.isoformat(),
                    payload_json,
                ),
            )
            self._append_event(
                connection,
                account_id,
                AuditEvent(
                    event_id=f"pretrade-decision-{sha256(decision.decision_id.encode()).hexdigest()[:20]}",
                    aggregate_type="paper_order",
                    aggregate_id=order_id,
                    event_type="pretrade_decision_recorded",
                    occurred_at=decision.evaluated_at,
                    actor="atlas-pretrade-gate",
                    source="paper-ledger",
                    payload_json=payload_json,
                ),
            )
        return True

    def get_pretrade_decision_payload(
        self, account_id: str, order_id: str
    ) -> dict[str, Any] | None:
        with self._reader() as connection:
            self._require_account(connection, account_id)
            row = connection.execute(
                """
                SELECT payload_json FROM pretrade_decisions
                WHERE account_id = ? AND order_id = ?
                """,
                (account_id, order_id),
            ).fetchone()
        return json.loads(row["payload_json"]) if row is not None else None

    def list_pretrade_decision_payloads(
        self,
        account_id: str,
        *,
        limit: int = 100,
    ) -> tuple[dict[str, Any], ...]:
        """Read bounded, ordered gate evidence for an audited paper account."""
        _require_text(account_id, "account_id")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 1_000:
            raise ValueError("limit must be an integer between 1 and 1,000")
        with self._reader() as connection:
            self._require_account(connection, account_id)
            rows = connection.execute(
                """
                SELECT payload_json FROM pretrade_decisions
                WHERE account_id = ?
                ORDER BY evaluated_at, decision_id
                LIMIT ?
                """,
                (account_id, limit),
            ).fetchall()
        return tuple(json.loads(row["payload_json"]) for row in rows)

    def apply_fill(self, account_id: str, fill: PaperFill) -> bool:
        """Apply one simulated fill exactly once in a single SQLite transaction."""
        if not isinstance(fill, PaperFill):
            raise TypeError("fill must be a PaperFill")
        fill_json = _json_dumps(_fill_payload(fill))

        with self._transaction() as connection:
            self._require_account(connection, account_id)
            existing_fill = connection.execute(
                """
                SELECT payload_json FROM fills
                WHERE account_id = ? AND fill_id = ?
                """,
                (account_id, fill.fill_id),
            ).fetchone()
            if existing_fill is not None:
                if existing_fill["payload_json"] == fill_json:
                    return False
                raise LedgerIntegrityError("fill_id already exists with different fill data")

            order_row = connection.execute(
                """
                SELECT payload_json FROM orders
                WHERE account_id = ? AND order_id = ?
                """,
                (account_id, fill.order_id),
            ).fetchone()
            if order_row is None:
                raise LedgerError("a fill cannot be applied without a recorded paper order")
            order = _order_from_payload(order_row["payload_json"])
            if order.status not in {
                PaperOrderStatus.ACCEPTED,
                PaperOrderStatus.PARTIALLY_FILLED,
            }:
                raise LedgerError("fills require an accepted, non-cancelled paper order")

            intent = order.intent
            proposal = intent.proposal
            if fill.intent_id != intent.intent_id:
                raise LedgerIntegrityError("fill intent_id does not match its paper order")
            if fill.instrument_id != proposal.instrument_id:
                raise LedgerIntegrityError("fill instrument does not match its paper order")
            if fill.side is not proposal.side:
                raise LedgerIntegrityError("fill side does not match its paper order")
            if fill.quote_currency != intent.quote_currency:
                raise LedgerIntegrityError("fill quote currency does not match its paper order")
            if fill.filled_at < order.submitted_at or fill.filled_at < order.updated_at:
                raise LedgerError("fill timestamp cannot precede order submission or latest state")
            existing_position = connection.execute(
                """
                SELECT marked_at FROM positions
                WHERE account_id = ? AND instrument_id = ?
                """,
                (account_id, fill.instrument_id),
            ).fetchone()
            if (
                existing_position is not None
                and fill.filled_at < datetime.fromisoformat(existing_position["marked_at"])
            ):
                raise LedgerError("fill timestamp cannot precede the current position mark")

            cumulative_quantity = order.filled_quantity + fill.quantity
            if cumulative_quantity > intent.quantity:
                raise LedgerError("cumulative fills cannot exceed the order intent quantity")
            previous_average = order.average_fill_price or Decimal("0")
            average_fill_price = (
                previous_average * order.filled_quantity + fill.price * fill.quantity
            ) / cumulative_quantity
            new_status = (
                PaperOrderStatus.FILLED
                if cumulative_quantity == intent.quantity
                else PaperOrderStatus.PARTIALLY_FILLED
            )
            updated_order = PaperOrder(
                order_id=order.order_id,
                intent=order.intent,
                status=new_status,
                submitted_at=order.submitted_at,
                updated_at=fill.filled_at,
                filled_quantity=cumulative_quantity,
                average_fill_price=average_fill_price,
            )

            if fill.side is Side.BUY:
                self._consume_cash_reservation(
                    connection, account_id, fill,
                    order_complete=new_status is PaperOrderStatus.FILLED,
                )
                self._apply_buy(connection, account_id, proposal.asset_class, fill)
            else:
                self._apply_sell(connection, account_id, proposal.asset_class, fill)

            connection.execute(
                """
                INSERT INTO fills(account_id, fill_id, order_id, payload_json)
                VALUES (?, ?, ?, ?)
                """,
                (account_id, fill.fill_id, fill.order_id, fill_json),
            )
            connection.execute(
                """
                UPDATE orders SET status = ?, payload_json = ?
                WHERE account_id = ? AND order_id = ?
                """,
                (
                    updated_order.status.value,
                    _json_dumps(_order_payload(updated_order)),
                    account_id,
                    updated_order.order_id,
                ),
            )

            event_id = f"fill-applied-{sha256(fill.fill_id.encode()).hexdigest()[:20]}"
            self._append_event(
                connection,
                account_id,
                AuditEvent(
                    event_id=event_id,
                    aggregate_type="paper_order",
                    aggregate_id=fill.order_id,
                    event_type="paper_fill_applied",
                    occurred_at=fill.filled_at,
                    actor="atlas-paper-simulator",
                    source="paper-ledger",
                    payload_json=_json_dumps(_fill_payload(fill)),
                ),
            )
        return True

    def _apply_buy(
        self,
        connection: sqlite3.Connection,
        account_id: str,
        asset_class: AssetClass,
        fill: PaperFill,
    ) -> None:
        cash_row = connection.execute(
            """
            SELECT settled_amount, reserved_amount FROM cash_balances
            WHERE account_id = ? AND currency = ?
            """,
            (account_id, fill.quote_currency),
        ).fetchone()
        if cash_row is None:
            raise InsufficientCashError(
                f"no {fill.quote_currency} cash balance exists for this paper account"
            )
        cash = CashBalance(
            fill.quote_currency,
            Decimal(cash_row["settled_amount"]),
            Decimal(cash_row["reserved_amount"]),
        )
        debit = fill.total_cash_debit
        if debit > cash.available_amount:
            raise InsufficientCashError(
                f"available {fill.quote_currency} cash is insufficient for simulated buy"
            )

        position_row = connection.execute(
            """
            SELECT asset_class, quantity, average_entry_price, cost_basis, quote_currency
            FROM positions WHERE account_id = ? AND instrument_id = ?
            """,
            (account_id, fill.instrument_id),
        ).fetchone()
        old_quantity = Decimal("0")
        old_cost_basis = Decimal("0")
        if position_row is not None:
            if (
                position_row["asset_class"] != asset_class.value
                or position_row["quote_currency"] != fill.quote_currency
            ):
                raise LedgerIntegrityError("existing position metadata conflicts with the fill")
            old_quantity = Decimal(position_row["quantity"])
            old_cost_basis = (
                Decimal(position_row["cost_basis"])
                if position_row["cost_basis"] is not None
                else old_quantity * Decimal(position_row["average_entry_price"])
            )

        new_quantity = old_quantity + fill.quantity
        new_cost_basis = old_cost_basis + fill.gross_notional + fill.fee_amount
        new_average_entry = new_cost_basis / new_quantity
        new_settled = cash.settled_amount - debit

        connection.execute(
            """
            UPDATE cash_balances SET settled_amount = ?
            WHERE account_id = ? AND currency = ?
            """,
            (str(new_settled), account_id, fill.quote_currency),
        )
        connection.execute(
            """
            INSERT INTO positions(
                account_id, instrument_id, asset_class, quantity,
                average_entry_price, cost_basis, mark_price, quote_currency, marked_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(account_id, instrument_id) DO UPDATE SET
                quantity = excluded.quantity,
                average_entry_price = excluded.average_entry_price,
                cost_basis = excluded.cost_basis,
                mark_price = excluded.mark_price,
                marked_at = excluded.marked_at
            """,
            (
                account_id,
                fill.instrument_id,
                asset_class.value,
                str(new_quantity),
                str(new_average_entry),
                str(new_cost_basis),
                str(fill.price),
                fill.quote_currency,
                fill.filled_at.isoformat(),
            ),
        )

    def _apply_sell(
        self,
        connection: sqlite3.Connection,
        account_id: str,
        asset_class: AssetClass,
        fill: PaperFill,
    ) -> None:
        position_row = connection.execute(
            """
            SELECT asset_class, quantity, average_entry_price, cost_basis, quote_currency
            FROM positions WHERE account_id = ? AND instrument_id = ?
            """,
            (account_id, fill.instrument_id),
        ).fetchone()
        if position_row is None:
            raise InsufficientPositionError("cannot sell an instrument with no owned position")
        if (
            position_row["asset_class"] != asset_class.value
            or position_row["quote_currency"] != fill.quote_currency
        ):
            raise LedgerIntegrityError("position metadata conflicts with the sell fill")

        position_quantity = Decimal(position_row["quantity"])
        position_cost_basis = (
            Decimal(position_row["cost_basis"])
            if position_row["cost_basis"] is not None
            else position_quantity * Decimal(position_row["average_entry_price"])
        )
        if fill.quantity > position_quantity:
            raise InsufficientPositionError("sell quantity exceeds the owned position")
        if fill.fee_amount > fill.gross_notional:
            raise LedgerError("sell fee cannot exceed gross sale proceeds")
        allocated_cost_basis = (
            position_cost_basis
            if fill.quantity == position_quantity
            else position_cost_basis * fill.quantity / position_quantity
        )

        cash_row = connection.execute(
            """
            SELECT settled_amount, reserved_amount FROM cash_balances
            WHERE account_id = ? AND currency = ?
            """,
            (account_id, fill.quote_currency),
        ).fetchone()
        current_settled = Decimal(cash_row["settled_amount"]) if cash_row else Decimal("0")
        reserved = Decimal(cash_row["reserved_amount"]) if cash_row else Decimal("0")
        proceeds = fill.gross_notional - fill.fee_amount
        connection.execute(
            """
            INSERT INTO cash_balances(
                account_id, currency, settled_amount, reserved_amount
            ) VALUES (?, ?, ?, ?)
            ON CONFLICT(account_id, currency) DO UPDATE SET
                settled_amount = excluded.settled_amount
            """,
            (account_id, fill.quote_currency, str(current_settled + proceeds), str(reserved)),
        )

        realized_delta = fill.gross_notional - allocated_cost_basis - fill.fee_amount
        realized_row = connection.execute(
            """
            SELECT amount FROM realized_pnl
            WHERE account_id = ? AND currency = ?
            """,
            (account_id, fill.quote_currency),
        ).fetchone()
        realized_total = (
            Decimal(realized_row["amount"]) if realized_row is not None else Decimal("0")
        ) + realized_delta
        connection.execute(
            """
            INSERT INTO realized_pnl(account_id, currency, amount) VALUES (?, ?, ?)
            ON CONFLICT(account_id, currency) DO UPDATE SET amount = excluded.amount
            """,
            (account_id, fill.quote_currency, str(realized_total)),
        )

        remaining = position_quantity - fill.quantity
        if remaining == 0:
            connection.execute(
                "DELETE FROM positions WHERE account_id = ? AND instrument_id = ?",
                (account_id, fill.instrument_id),
            )
        else:
            connection.execute(
                """
                UPDATE positions
                SET quantity = ?, average_entry_price = ?, cost_basis = ?,
                    mark_price = ?, marked_at = ?
                WHERE account_id = ? AND instrument_id = ?
                """,
                (
                    str(remaining),
                    str((position_cost_basis - allocated_cost_basis) / remaining),
                    str(position_cost_basis - allocated_cost_basis),
                    str(fill.price),
                    fill.filled_at.isoformat(),
                    account_id,
                    fill.instrument_id,
                ),
            )

    def apply_corporate_action(
        self,
        account_id: str,
        event: StockSplit | CashDividend | UnsupportedCorporateAction,
        *,
        applied_at: datetime,
    ) -> bool:
        """Apply one equity action once, before ex-date fills or marks.

        Action dates use the UTC calendar. Source/event identity is immutable
        within an account; a changed source revision requires a clean replay.
        """
        if isinstance(event, UnsupportedCorporateAction):
            raise LedgerError(
                f"unsupported corporate action cannot be applied: {event.action_type}"
            )
        if not isinstance(event, (StockSplit, CashDividend)):
            raise TypeError("event must be a StockSplit or CashDividend")
        applied = _utc(applied_at, "applied_at")
        if applied.date() != event.ex_date:
            raise ValueError("applied_at must fall on the event ex_date in UTC")
        action_payload = _corporate_action_payload(event)
        action_json = _json_dumps(action_payload)
        action_hash = sha256(
            f"{event.source}|{event.event_id}".encode()
        ).hexdigest()[:20]

        with self._transaction() as connection:
            self._require_account(connection, account_id)
            existing = connection.execute(
                """
                SELECT payload_json FROM corporate_actions
                WHERE account_id = ? AND source = ? AND event_id = ?
                """,
                (account_id, event.source, event.event_id),
            ).fetchone()
            if existing is not None:
                if existing["payload_json"] == action_json:
                    return False
                raise LedgerIntegrityError(
                    "corporate action source/event ID already exists with different data or revision"
                )

            later_events = connection.execute(
                """
                SELECT event_type, payload_json FROM audit_events
                WHERE account_id = ?
                  AND event_type IN ('paper_fill_applied', 'position_marked')
                  AND occurred_at >= ?
                ORDER BY sequence
                """,
                (account_id, applied.isoformat()),
            ).fetchall()
            for row in later_events:
                try:
                    prior_payload = json.loads(row["payload_json"])
                except json.JSONDecodeError as exc:
                    raise LedgerIntegrityError(
                        "stored instrument event is invalid or unreadable"
                    ) from exc
                if prior_payload.get("instrument_id") == event.instrument_id:
                    raise LedgerError(
                        "corporate action must be applied before fills or marks on its ex-date"
                    )

            position_row = connection.execute(
                """
                SELECT asset_class, quantity, average_entry_price, cost_basis,
                       mark_price, quote_currency, marked_at
                FROM positions WHERE account_id = ? AND instrument_id = ?
                """,
                (account_id, event.instrument_id),
            ).fetchone()
            accounting: dict[str, str] = {}

            if isinstance(event, StockSplit):
                open_orders = connection.execute(
                    """
                    SELECT payload_json FROM orders
                    WHERE account_id = ? AND status IN (?, ?, ?)
                    """,
                    (
                        account_id,
                        PaperOrderStatus.PENDING_REVIEW.value,
                        PaperOrderStatus.ACCEPTED.value,
                        PaperOrderStatus.PARTIALLY_FILLED.value,
                    ),
                ).fetchall()
                for row in open_orders:
                    order = _order_from_payload(row["payload_json"])
                    if order.intent.proposal.instrument_id == event.instrument_id:
                        raise LedgerError(
                            "cancel or resolve open orders for the instrument before applying a split"
                        )

                if position_row is not None:
                    if position_row["asset_class"] != AssetClass.EQUITY.value:
                        raise LedgerIntegrityError(
                            "stock splits can only be applied to equity positions"
                        )
                    old_quantity = Decimal(position_row["quantity"])
                    old_cost_basis = (
                        Decimal(position_row["cost_basis"])
                        if position_row["cost_basis"] is not None
                        else old_quantity * Decimal(position_row["average_entry_price"])
                    )
                    old_average = Decimal(position_row["average_entry_price"])
                    old_mark = Decimal(position_row["mark_price"])
                    new_quantity = old_quantity * event.new_shares_per_old_share
                    new_average = old_cost_basis / new_quantity
                    new_mark = old_mark / event.new_shares_per_old_share
                    connection.execute(
                        """
                        UPDATE positions
                        SET quantity = ?, average_entry_price = ?, cost_basis = ?,
                            mark_price = ?
                        WHERE account_id = ? AND instrument_id = ?
                        """,
                        (
                            str(new_quantity),
                            str(new_average),
                            str(old_cost_basis),
                            str(new_mark),
                            account_id,
                            event.instrument_id,
                        ),
                    )
                    accounting = {
                        "previous_quantity": str(old_quantity),
                        "new_quantity": str(new_quantity),
                        "previous_average_entry_price": str(old_average),
                        "new_average_entry_price": str(new_average),
                        "previous_mark_price": str(old_mark),
                        "new_mark_price": str(new_mark),
                        "cost_basis_before": str(old_cost_basis),
                        "cost_basis_after": str(old_cost_basis),
                        "market_value_before": str(old_quantity * old_mark),
                        "market_value_after": str(new_quantity * new_mark),
                    }
            else:
                entitled_quantity = Decimal("0")
                if position_row is not None:
                    if position_row["asset_class"] != AssetClass.EQUITY.value:
                        raise LedgerIntegrityError(
                            "cash dividends can only be applied to equity positions"
                        )
                    if position_row["quote_currency"] != event.currency:
                        raise LedgerError(
                            "cash dividend currency must match the position quote currency"
                        )
                    entitled_quantity = Decimal(position_row["quantity"])
                receivable_amount = entitled_quantity * event.gross_amount_per_share
                accounting = {
                    "entitled_quantity": str(entitled_quantity),
                    "gross_amount_per_share": str(event.gross_amount_per_share),
                    "receivable_amount": str(receivable_amount),
                    "currency": event.currency,
                }

            connection.execute(
                """
                INSERT INTO corporate_actions(
                    account_id, source, event_id, payload_json, applied_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    account_id,
                    event.source,
                    event.event_id,
                    action_json,
                    applied.isoformat(),
                ),
            )

            if isinstance(event, CashDividend) and position_row is not None:
                receivable_amount = (
                    Decimal(position_row["quantity"]) * event.gross_amount_per_share
                )
                if receivable_amount > 0:
                    receivable = DividendReceivable(
                        source=event.source,
                        event_id=event.event_id,
                        instrument_id=event.instrument_id,
                        ex_date=event.ex_date,
                        payment_date=event.payment_date,
                        entitled_quantity=Decimal(position_row["quantity"]),
                        gross_amount_per_share=event.gross_amount_per_share,
                        amount=receivable_amount,
                        currency=event.currency,
                        accrued_at=applied,
                    )
                    receivable_json = _json_dumps(
                        _dividend_receivable_payload(receivable)
                    )
                    connection.execute(
                        """
                        INSERT INTO dividend_receivables(
                            account_id, source, event_id, payload_json
                        ) VALUES (?, ?, ?, ?)
                        """,
                        (account_id, event.source, event.event_id, receivable_json),
                    )
                    realized_row = connection.execute(
                        """
                        SELECT amount FROM realized_pnl
                        WHERE account_id = ? AND currency = ?
                        """,
                        (account_id, event.currency),
                    ).fetchone()
                    realized_total = (
                        Decimal(realized_row["amount"])
                        if realized_row is not None
                        else Decimal("0")
                    ) + receivable_amount
                    connection.execute(
                        """
                        INSERT INTO realized_pnl(account_id, currency, amount)
                        VALUES (?, ?, ?)
                        ON CONFLICT(account_id, currency) DO UPDATE SET amount = excluded.amount
                        """,
                        (account_id, event.currency, str(realized_total)),
                    )

            audit_payload = {
                **action_payload,
                "applied_at": applied.isoformat(),
                "accounting": accounting,
            }
            self._append_event(
                connection,
                account_id,
                AuditEvent(
                    event_id=f"corporate-action-{action_hash}",
                    aggregate_type="paper_position",
                    aggregate_id=event.instrument_id,
                    event_type="corporate_action_applied",
                    occurred_at=applied,
                    actor="atlas-corporate-action-processor",
                    source=event.source,
                    payload_json=_json_dumps(audit_payload),
                ),
            )
        return True

    def settle_due_dividends(
        self,
        account_id: str,
        *,
        as_of: datetime,
    ) -> tuple[DividendReceivable, ...]:
        """Credit due dividend receivables once, without recognizing P&L again."""
        settled_at = _utc(as_of, "as_of")
        with self._transaction() as connection:
            self._require_account(connection, account_id)
            rows = connection.execute(
                """
                SELECT r.payload_json
                FROM dividend_receivables AS r
                LEFT JOIN dividend_payments AS p
                  ON p.account_id = r.account_id
                 AND p.source = r.source
                 AND p.event_id = r.event_id
                WHERE r.account_id = ? AND p.event_id IS NULL
                """,
                (account_id,),
            ).fetchall()
            due = sorted(
                (
                    _dividend_receivable_from_payload(row["payload_json"])
                    for row in rows
                ),
                key=lambda item: (
                    item.payment_date, item.currency, item.source, item.event_id
                ),
            )
            matured = tuple(
                item for item in due if item.payment_date <= settled_at.date()
            )
            for receivable in matured:
                payment_payload = {
                    "source": receivable.source,
                    "event_id": receivable.event_id,
                    "instrument_id": receivable.instrument_id,
                    "payment_date": receivable.payment_date.isoformat(),
                    "currency": receivable.currency,
                    "amount": str(receivable.amount),
                    "paid_at": settled_at.isoformat(),
                }
                payment_json = _json_dumps(payment_payload)
                connection.execute(
                    """
                    INSERT INTO dividend_payments(
                        account_id, source, event_id, payload_json
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (
                        account_id,
                        receivable.source,
                        receivable.event_id,
                        payment_json,
                    ),
                )
                cash_row = connection.execute(
                    """
                    SELECT settled_amount, reserved_amount FROM cash_balances
                    WHERE account_id = ? AND currency = ?
                    """,
                    (account_id, receivable.currency),
                ).fetchone()
                settled_cash = (
                    Decimal(cash_row["settled_amount"])
                    if cash_row is not None
                    else Decimal("0")
                )
                reserved_cash = (
                    Decimal(cash_row["reserved_amount"])
                    if cash_row is not None
                    else Decimal("0")
                )
                connection.execute(
                    """
                    INSERT INTO cash_balances(
                        account_id, currency, settled_amount, reserved_amount
                    ) VALUES (?, ?, ?, ?)
                    ON CONFLICT(account_id, currency) DO UPDATE SET
                        settled_amount = excluded.settled_amount
                    """,
                    (
                        account_id,
                        receivable.currency,
                        str(settled_cash + receivable.amount),
                        str(reserved_cash),
                    ),
                )
                payment_hash = sha256(
                    f"{receivable.source}|{receivable.event_id}".encode()
                ).hexdigest()[:20]
                self._append_event(
                    connection,
                    account_id,
                    AuditEvent(
                        event_id=f"dividend-payment-{payment_hash}",
                        aggregate_type="paper_dividend",
                        aggregate_id=f"{receivable.source}:{receivable.event_id}",
                        event_type="cash_dividend_paid",
                        occurred_at=settled_at,
                        actor="atlas-corporate-action-processor",
                        source=receivable.source,
                        payload_json=payment_json,
                    ),
                )
        return matured

    def get_dividend_receivables(
        self, account_id: str
    ) -> tuple[DividendReceivable, ...]:
        """Return unpaid dividend receivables in deterministic order."""
        with self._reader() as connection:
            self._require_account(connection, account_id)
            rows = connection.execute(
                """
                SELECT r.payload_json
                FROM dividend_receivables AS r
                LEFT JOIN dividend_payments AS p
                  ON p.account_id = r.account_id
                 AND p.source = r.source
                 AND p.event_id = r.event_id
                WHERE r.account_id = ? AND p.event_id IS NULL
                """,
                (account_id,),
            ).fetchall()
        receivables = tuple(
            _dividend_receivable_from_payload(row["payload_json"])
            for row in rows
        )
        return tuple(sorted(
            receivables,
            key=lambda item: (
                item.payment_date, item.currency, item.source, item.event_id
            ),
        ))

    def mark_to_market(
        self,
        account_id: str,
        instrument_id: str,
        *,
        price: Decimal,
        marked_at: datetime,
    ) -> bool:
        """Update a position mark without creating a fill or changing cash."""
        _require_text(instrument_id, "instrument_id")
        _require_amount(price, "price", allow_zero=False)
        marked = _utc(marked_at, "marked_at")
        event_suffix = sha256(
            f"{account_id}|{instrument_id}|{marked.isoformat()}".encode()
        ).hexdigest()[:20]
        payload = {
            "account_id": account_id,
            "instrument_id": instrument_id,
            "price": str(price),
            "marked_at": marked.isoformat(),
        }

        with self._transaction() as connection:
            self._require_account(connection, account_id)
            position = connection.execute(
                """
                SELECT mark_price, marked_at FROM positions
                WHERE account_id = ? AND instrument_id = ?
                """,
                (account_id, instrument_id),
            ).fetchone()
            if position is None:
                raise LedgerError(f"position not found for mark: {instrument_id}")
            old_time = datetime.fromisoformat(position["marked_at"])
            old_price = Decimal(position["mark_price"])
            if marked < old_time:
                raise LedgerError("mark timestamp cannot move backwards")
            if marked == old_time:
                if price == old_price:
                    return False
                raise LedgerIntegrityError("a mark timestamp cannot be reused with a new price")

            connection.execute(
                """
                UPDATE positions SET mark_price = ?, marked_at = ?
                WHERE account_id = ? AND instrument_id = ?
                """,
                (str(price), marked.isoformat(), account_id, instrument_id),
            )
            self._append_event(
                connection,
                account_id,
                AuditEvent(
                    event_id=f"position-mark-{event_suffix}",
                    aggregate_type="paper_position",
                    aggregate_id=f"{account_id}:{instrument_id}",
                    event_type="position_marked",
                    occurred_at=marked,
                    actor="atlas-market-data",
                    source="paper-ledger",
                    payload_json=_json_dumps(payload),
                ),
            )
        return True

    def get_order(self, account_id: str, order_id: str) -> PaperOrder | None:
        with self._reader() as connection:
            self._require_account(connection, account_id)
            row = connection.execute(
                "SELECT payload_json FROM orders WHERE account_id = ? AND order_id = ?",
                (account_id, order_id),
            ).fetchone()
        return _order_from_payload(row["payload_json"]) if row is not None else None

    def get_cash_balances(self, account_id: str) -> tuple[CashBalance, ...]:
        with self._reader() as connection:
            self._require_account(connection, account_id)
            rows = connection.execute(
                """
                SELECT currency, settled_amount, reserved_amount
                FROM cash_balances WHERE account_id = ? ORDER BY currency
                """,
                (account_id,),
            ).fetchall()
        return tuple(
            CashBalance(
                row["currency"],
                Decimal(row["settled_amount"]),
                Decimal(row["reserved_amount"]),
            )
            for row in rows
        )

    def get_positions(self, account_id: str) -> tuple[Position, ...]:
        with self._reader() as connection:
            self._require_account(connection, account_id)
            rows = connection.execute(
                """
                SELECT instrument_id, asset_class, quantity, average_entry_price,
                       cost_basis, mark_price, quote_currency, marked_at
                FROM positions WHERE account_id = ? ORDER BY instrument_id
                """,
                (account_id,),
            ).fetchall()
        return tuple(
            Position(
                instrument_id=row["instrument_id"],
                asset_class=AssetClass(row["asset_class"]),
                quantity=Decimal(row["quantity"]),
                average_entry_price=Decimal(row["average_entry_price"]),
                mark_price=Decimal(row["mark_price"]),
                quote_currency=row["quote_currency"],
                marked_at=datetime.fromisoformat(row["marked_at"]),
                total_cost_basis=(
                    Decimal(row["cost_basis"])
                    if row["cost_basis"] is not None else None
                ),
            )
            for row in rows
        )

    def get_fills(self, account_id: str) -> tuple[PaperFill, ...]:
        with self._reader() as connection:
            self._require_account(connection, account_id)
            rows = connection.execute(
                """
                SELECT payload_json FROM fills
                WHERE account_id = ? ORDER BY rowid
                """,
                (account_id,),
            ).fetchall()
        return tuple(_fill_from_payload(row["payload_json"]) for row in rows)

    def get_portfolio_snapshot(
        self,
        account_id: str,
        *,
        snapshot_id: str,
        captured_at: datetime,
        fx_rates: Mapping[str, Decimal] | None = None,
    ) -> PortfolioSnapshot:
        """Build a base-currency snapshot; non-base assets require explicit FX rates."""
        _require_text(snapshot_id, "snapshot_id")
        captured = _utc(captured_at, "captured_at")
        rate_map = dict(fx_rates or {})
        for currency, rate in rate_map.items():
            _require_currency(currency, "fx_rates currency")
            _require_amount(rate, f"fx_rates[{currency}]", allow_zero=False)

        with self._reader() as connection:
            account = self._require_account(connection, account_id)
            base_currency = account["base_currency"]
            cash_rows = connection.execute(
                """
                SELECT currency, settled_amount, reserved_amount
                FROM cash_balances WHERE account_id = ? ORDER BY currency
                """,
                (account_id,),
            ).fetchall()
            position_rows = connection.execute(
                """
                SELECT instrument_id, asset_class, quantity, average_entry_price,
                       cost_basis, mark_price, quote_currency, marked_at
                FROM positions WHERE account_id = ? ORDER BY instrument_id
                """,
                (account_id,),
            ).fetchall()
            realized_rows = connection.execute(
                "SELECT currency, amount FROM realized_pnl WHERE account_id = ?",
                (account_id,),
            ).fetchall()
            receivable_rows = connection.execute(
                """
                SELECT r.payload_json
                FROM dividend_receivables AS r
                LEFT JOIN dividend_payments AS p
                  ON p.account_id = r.account_id
                 AND p.source = r.source
                 AND p.event_id = r.event_id
                WHERE r.account_id = ? AND p.event_id IS NULL
                """,
                (account_id,),
            ).fetchall()
            latest_event = connection.execute(
                "SELECT MAX(occurred_at) AS latest_at FROM audit_events WHERE account_id = ?",
                (account_id,),
            ).fetchone()

        if latest_event is not None and latest_event["latest_at"] is not None:
            latest_at = datetime.fromisoformat(latest_event["latest_at"])
            if captured < latest_at:
                raise LedgerError(
                    "snapshot captured_at cannot precede the latest recorded ledger event"
                )

        cash_balances = tuple(
            CashBalance(
                row["currency"],
                Decimal(row["settled_amount"]),
                Decimal(row["reserved_amount"]),
            )
            for row in cash_rows
        )
        positions = tuple(
            Position(
                instrument_id=row["instrument_id"],
                asset_class=AssetClass(row["asset_class"]),
                quantity=Decimal(row["quantity"]),
                average_entry_price=Decimal(row["average_entry_price"]),
                mark_price=Decimal(row["mark_price"]),
                quote_currency=row["quote_currency"],
                marked_at=datetime.fromisoformat(row["marked_at"]),
                total_cost_basis=(
                    Decimal(row["cost_basis"])
                    if row["cost_basis"] is not None else None
                ),
            )
            for row in position_rows
        )
        dividend_receivables = tuple(
            sorted(
                (
                    receivable
                    for row in receivable_rows
                    for receivable in (
                        _dividend_receivable_from_payload(row["payload_json"]),
                    )
                    if receivable.accrued_at <= captured
                ),
                key=lambda item: (
                    item.payment_date, item.currency, item.source, item.event_id
                ),
            )
        )

        def rate_for(currency: str) -> Decimal:
            if currency == base_currency:
                return Decimal("1")
            rate = rate_map.get(currency)
            if rate is None:
                raise ValueError(
                    f"an explicit {currency}-to-{base_currency} FX rate is required"
                )
            return rate

        equity = sum(
            (cash.settled_amount * rate_for(cash.currency) for cash in cash_balances),
            Decimal("0"),
        )
        gross_exposure = sum(
            (position.market_value * rate_for(position.quote_currency) for position in positions),
            Decimal("0"),
        )
        equity += gross_exposure
        equity += sum(
            (
                receivable.amount * rate_for(receivable.currency)
                for receivable in dividend_receivables
            ),
            Decimal("0"),
        )
        unrealized_pnl = sum(
            (position.unrealized_pnl * rate_for(position.quote_currency) for position in positions),
            Decimal("0"),
        )
        realized_pnl = sum(
            (
                Decimal(row["amount"]) * rate_for(row["currency"])
                for row in realized_rows
            ),
            Decimal("0"),
        )

        return PortfolioSnapshot(
            snapshot_id=snapshot_id,
            captured_at=captured,
            base_currency=base_currency,
            cash_balances=cash_balances,
            positions=positions,
            equity=equity,
            gross_exposure=gross_exposure,
            realized_pnl=realized_pnl,
            unrealized_pnl=unrealized_pnl,
            dividend_receivables=dividend_receivables,
        )

    def verify_audit_chain(self, account_id: str) -> bool:
        """Verify the stored per-account audit hash chain."""
        with self._reader() as connection:
            self._require_account(connection, account_id)
            rows = connection.execute(
                """
                SELECT event_id, aggregate_type, aggregate_id, event_type, occurred_at,
                       actor, source, payload_json, schema_version, previous_hash, event_hash
                FROM audit_events WHERE account_id = ? ORDER BY sequence
                """,
                (account_id,),
            ).fetchall()

        previous_hash = ""
        for row in rows:
            if row["previous_hash"] != previous_hash:
                return False
            event_data = {
                "event_id": row["event_id"],
                "aggregate_type": row["aggregate_type"],
                "aggregate_id": row["aggregate_id"],
                "event_type": row["event_type"],
                "occurred_at": row["occurred_at"],
                "actor": row["actor"],
                "source": row["source"],
                "payload_json": row["payload_json"],
                "schema_version": row["schema_version"],
                "previous_hash": previous_hash,
            }
            expected_hash = sha256(_json_dumps(event_data).encode()).hexdigest()
            if row["event_hash"] != expected_hash:
                return False
            previous_hash = expected_hash
        return True

    def _append_event(
        self,
        connection: sqlite3.Connection,
        account_id: str,
        event: AuditEvent,
    ) -> bool:
        existing = connection.execute(
            """
            SELECT aggregate_type, aggregate_id, event_type, occurred_at, actor,
                   source, payload_json, schema_version
            FROM audit_events WHERE account_id = ? AND event_id = ?
            """,
            (account_id, event.event_id),
        ).fetchone()

        if existing is not None:
            expected = (
                event.aggregate_type,
                event.aggregate_id,
                event.event_type,
                event.occurred_at.isoformat(),
                event.actor,
                event.source,
                event.payload_json,
                event.schema_version,
            )
            actual = tuple(existing[key] for key in (
                "aggregate_type", "aggregate_id", "event_type", "occurred_at",
                "actor", "source", "payload_json", "schema_version",
            ))
            if actual == expected:
                return False
            raise LedgerIntegrityError("audit event_id already exists with different content")

        last = connection.execute(
            """
            SELECT event_hash, occurred_at FROM audit_events
            WHERE account_id = ? ORDER BY sequence DESC LIMIT 1
            """,
            (account_id,),
        ).fetchone()
        if last is not None:
            last_occurred_at = datetime.fromisoformat(last["occurred_at"])
            if event.occurred_at < last_occurred_at:
                raise LedgerError("audit event timestamp cannot move backwards")
        previous_hash = last["event_hash"] if last is not None else ""
        event_data = {
            "event_id": event.event_id,
            "aggregate_type": event.aggregate_type,
            "aggregate_id": event.aggregate_id,
            "event_type": event.event_type,
            "occurred_at": event.occurred_at.isoformat(),
            "actor": event.actor,
            "source": event.source,
            "payload_json": event.payload_json,
            "schema_version": event.schema_version,
            "previous_hash": previous_hash,
        }
        event_hash = sha256(_json_dumps(event_data).encode()).hexdigest()
        connection.execute(
            """
            INSERT INTO audit_events(
                account_id, event_id, aggregate_type, aggregate_id, event_type,
                occurred_at, actor, source, payload_json, schema_version,
                previous_hash, event_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                account_id,
                event.event_id,
                event.aggregate_type,
                event.aggregate_id,
                event.event_type,
                event.occurred_at.isoformat(),
                event.actor,
                event.source,
                event.payload_json,
                event.schema_version,
                previous_hash,
                event_hash,
            ),
        )
        return True

