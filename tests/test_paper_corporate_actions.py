from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
import sqlite3

import pytest

from atlas_quant.compliance.policy import (
    ComplianceDecision,
    ReviewStatus,
    ShariahReview,
    Side,
    TradeProposal,
    TransactionKind,
)
from atlas_quant.data.corporate_actions import (
    CashDividend,
    StockSplit,
    UnsupportedCorporateAction,
)
from atlas_quant.models import AssetClass
from atlas_quant.paper.contracts import (
    OrderIntent,
    PaperFill,
    PaperOrder,
    PaperOrderStatus,
    RiskDecision,
    RiskOutcome,
)
from atlas_quant.paper.ledger import (
    LedgerError,
    LedgerIntegrityError,
    PaperLedger,
)
from atlas_quant.paper.pretrade import PreTradeDecision, order_intent_fingerprint


NOW = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)
EX_DATE = date(2026, 12, 16)
EX_DATE_START = datetime(2026, 12, 16, 0, 0, tzinfo=UTC)
PAYMENT_DATE = date(2026, 12, 30)


def _ledger(tmp_path):
    ledger = PaperLedger(tmp_path / "corporate-actions.sqlite3")
    ledger.create_account(
        "corporate-actions-account",
        base_currency="USD",
        opening_cash={"USD": Decimal("1000")},
        created_at=NOW,
    )
    return ledger


def _review():
    return ShariahReview(
        instrument_id="ABC",
        status=ReviewStatus.APPROVED,
        reviewer="TEST FIXTURE ONLY",
        methodology="TEST FIXTURE ONLY",
        decision_reference="TEST-ONLY-NOT-ADVISER-APPROVAL",
        reviewed_at=NOW - timedelta(days=1),
        expires_at=NOW + timedelta(days=30),
        transaction_scope="spot",
    )


def _buy_position(ledger, *, quantity="2", asset_class=AssetClass.EQUITY):
    intent = OrderIntent(
        intent_id="corporate-actions-buy-intent",
        proposal=TradeProposal(
            instrument_id="ABC",
            asset_class=asset_class,
            side=Side.BUY,
            transaction_kind=TransactionKind.SPOT,
            cash_funded=True,
        ),
        quantity=Decimal(quantity),
        quote_currency="USD",
        strategy_id="corporate-actions-test",
        strategy_version="1",
        proposed_at=NOW,
        reference_price=Decimal("100"),
    )
    order = PaperOrder(
        order_id="corporate-actions-buy",
        intent=intent,
        status=PaperOrderStatus.PENDING_REVIEW,
        submitted_at=NOW,
        updated_at=NOW,
    )
    ledger.record_order("corporate-actions-account", order)

    evaluated_at = NOW + timedelta(seconds=1)
    risk = RiskDecision(
        decision_id="corporate-actions-risk",
        intent_id=intent.intent_id,
        outcome=RiskOutcome.APPROVED,
        evaluated_at=evaluated_at,
        policy_version="test-risk",
        applied_rules=("test_fixture_only",),
        rejection_codes=(),
        explanation="Test fixture only.",
    )
    gate = PreTradeDecision(
        decision_id="corporate-actions-gate",
        intent_id=intent.intent_id,
        evaluated_at=evaluated_at,
        compliance_decision=ComplianceDecision(
            policy_checks_passed=True,
            code="policy_checks_passed",
            explanation="Test fixture only; not a religious ruling.",
            policy_version="test-policy",
            review_required=True,
        ),
        risk_decision=risk,
        review=_review(),
        allowed=True,
        intent_fingerprint=order_intent_fingerprint(intent),
    )
    ledger.record_pretrade_decision(
        "corporate-actions-account", order.order_id, gate
    )
    accepted = PaperOrder(
        order_id=order.order_id,
        intent=intent,
        status=PaperOrderStatus.ACCEPTED,
        submitted_at=NOW,
        updated_at=NOW + timedelta(seconds=2),
    )
    ledger.record_order("corporate-actions-account", accepted)
    fill = PaperFill(
        fill_id="corporate-actions-buy-fill",
        order_id=order.order_id,
        intent_id=intent.intent_id,
        instrument_id="ABC",
        side=Side.BUY,
        quantity=Decimal(quantity),
        price=Decimal("100"),
        quote_currency="USD",
        fee_amount=Decimal("0.20"),
        fee_currency="USD",
        slippage_bps=Decimal("0"),
        filled_at=NOW + timedelta(seconds=2),
    )
    ledger.apply_fill("corporate-actions-account", fill)
    return ledger.get_portfolio_snapshot(
        "corporate-actions-account",
        snapshot_id="before-actions",
        captured_at=NOW + timedelta(seconds=3),
    )


def _split(**changes):
    values = {
        "event_id": "split-2026-12",
        "instrument_id": "ABC",
        "ex_date": EX_DATE,
        "new_shares_per_old_share": Decimal("2"),
        "source": "test-provider",
        "source_revision": "revision-1",
    }
    values.update(changes)
    return StockSplit(**values)


def _dividend(**changes):
    values = {
        "event_id": "dividend-2026-12",
        "instrument_id": "ABC",
        "ex_date": EX_DATE,
        "payment_date": PAYMENT_DATE,
        "gross_amount_per_share": Decimal("1.25"),
        "currency": "USD",
        "source": "test-provider",
        "source_revision": "revision-1",
        "declaration_date": date(2026, 12, 1),
        "record_date": date(2026, 12, 17),
    }
    values.update(changes)
    return CashDividend(**values)


def _snapshot(ledger, snapshot_id, captured_at):
    return ledger.get_portfolio_snapshot(
        "corporate-actions-account",
        snapshot_id=snapshot_id,
        captured_at=captured_at,
    )


def test_split_adjusts_units_price_and_average_cost_without_creating_pnl(tmp_path):
    ledger = _ledger(tmp_path)
    before = _buy_position(ledger)
    old_position = before.positions[0]
    old_cash = before.cash_balances[0].settled_amount

    assert ledger.apply_corporate_action(
        "corporate-actions-account", _split(), applied_at=EX_DATE_START
    )
    after = _snapshot(ledger, "after-split", EX_DATE_START + timedelta(seconds=1))
    position = after.positions[0]

    assert position.quantity == Decimal("4")
    assert position.average_entry_price == Decimal("50.05")
    assert position.mark_price == Decimal("50")
    assert position.cost_basis == old_position.cost_basis
    assert position.market_value == old_position.market_value
    assert after.cash_balances[0].settled_amount == old_cash
    assert after.realized_pnl == Decimal("0")
    assert after.unrealized_pnl == old_position.unrealized_pnl
    assert after.equity == before.equity
    assert ledger.verify_audit_chain("corporate-actions-account")


def test_fractional_ratio_split_preserves_exact_total_cost_basis(tmp_path):
    ledger = _ledger(tmp_path)
    before = _buy_position(ledger)
    assert before.positions[0].cost_basis == Decimal("200.20")

    ledger.apply_corporate_action(
        "corporate-actions-account",
        _split(new_shares_per_old_share=Decimal("1.5")),
        applied_at=EX_DATE_START,
    )
    position = ledger.get_positions("corporate-actions-account")[0]

    assert position.quantity == Decimal("3.0")
    assert position.cost_basis == Decimal("200.20")
    assert position.average_entry_price == Decimal("200.20") / Decimal("3.0")


def test_split_is_idempotent_but_conflicting_source_revision_is_rejected(tmp_path):
    ledger = _ledger(tmp_path)
    _buy_position(ledger)
    event = _split()
    assert ledger.apply_corporate_action(
        "corporate-actions-account", event, applied_at=EX_DATE_START
    )
    assert not ledger.apply_corporate_action(
        "corporate-actions-account", event, applied_at=EX_DATE_START
    )
    with pytest.raises(LedgerIntegrityError, match="different data or revision"):
        ledger.apply_corporate_action(
            "corporate-actions-account",
            _split(
                new_shares_per_old_share=Decimal("3"),
                source_revision="revision-2",
            ),
            applied_at=EX_DATE_START,
        )
    position = ledger.get_positions("corporate-actions-account")[0]
    assert position.quantity == Decimal("4")


def test_existing_ledger_positions_migrate_cost_basis(tmp_path):
    database = tmp_path / "legacy-paper.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            CREATE TABLE accounts (
                account_id TEXT PRIMARY KEY,
                base_currency TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT INTO accounts(account_id, base_currency, created_at)
            VALUES (?, ?, ?)
            """,
            ("legacy-account", "USD", NOW.isoformat()),
        )
        connection.execute(
            """
            CREATE TABLE positions (
                account_id TEXT NOT NULL,
                instrument_id TEXT NOT NULL,
                asset_class TEXT NOT NULL,
                quantity TEXT NOT NULL,
                average_entry_price TEXT NOT NULL,
                mark_price TEXT NOT NULL,
                quote_currency TEXT NOT NULL,
                marked_at TEXT NOT NULL,
                PRIMARY KEY (account_id, instrument_id)
            )
            """
        )
        connection.execute(
            """
            INSERT INTO positions(
                account_id, instrument_id, asset_class, quantity,
                average_entry_price, mark_price, quote_currency, marked_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "legacy-account", "ABC", "equity", "2", "100.1",
                "100", "USD", NOW.isoformat(),
            ),
        )

    ledger = PaperLedger(database)
    position = ledger.get_positions("legacy-account")[0]
    assert position.cost_basis == Decimal("200.2")


def test_corporate_actions_reject_non_equity_positions(tmp_path):
    ledger = _ledger(tmp_path)
    _buy_position(ledger, asset_class=AssetClass.CRYPTO)
    with pytest.raises(LedgerIntegrityError, match="only be applied to equity"):
        ledger.apply_corporate_action(
            "corporate-actions-account", _split(), applied_at=EX_DATE_START
        )
    with pytest.raises(LedgerIntegrityError, match="only be applied to equity"):
        ledger.apply_corporate_action(
            "corporate-actions-account", _dividend(), applied_at=EX_DATE_START
        )


def test_split_rejects_instrument_with_open_orders(tmp_path):
    ledger = _ledger(tmp_path)
    _buy_position(ledger)
    # A later pending order must be resolved before a split can change units.
    intent = OrderIntent(
        intent_id="open-order-intent",
        proposal=TradeProposal(
            instrument_id="ABC",
            asset_class=AssetClass.EQUITY,
            side=Side.BUY,
            transaction_kind=TransactionKind.SPOT,
            cash_funded=True,
        ),
        quantity=Decimal("1"),
        quote_currency="USD",
        strategy_id="corporate-actions-test",
        strategy_version="1",
        proposed_at=EX_DATE_START,
        reference_price=Decimal("50"),
    )
    order = PaperOrder(
        order_id="open-order",
        intent=intent,
        status=PaperOrderStatus.PENDING_REVIEW,
        submitted_at=EX_DATE_START,
        updated_at=EX_DATE_START,
    )
    ledger.record_order("corporate-actions-account", order)
    with pytest.raises(LedgerError, match="open orders"):
        ledger.apply_corporate_action(
            "corporate-actions-account", _split(), applied_at=EX_DATE_START
        )


def test_dividend_accrues_receivable_and_settlement_transfers_it_to_cash_once(tmp_path):
    ledger = _ledger(tmp_path)
    before = _buy_position(ledger)
    opening_cash = before.cash_balances[0].settled_amount

    assert ledger.apply_corporate_action(
        "corporate-actions-account", _dividend(), applied_at=EX_DATE_START
    )
    ex_date_snapshot = _snapshot(
        ledger, "dividend-accrued", EX_DATE_START + timedelta(seconds=1)
    )
    assert ex_date_snapshot.cash_balances[0].settled_amount == opening_cash
    assert len(ex_date_snapshot.dividend_receivables) == 1
    receivable = ex_date_snapshot.dividend_receivables[0]
    assert receivable.entitled_quantity == Decimal("2")
    assert receivable.amount == Decimal("2.50")
    assert ex_date_snapshot.realized_pnl == Decimal("2.50")
    assert ex_date_snapshot.equity == before.equity + Decimal("2.50")

    assert ledger.settle_due_dividends(
        "corporate-actions-account",
        as_of=datetime(2026, 12, 29, 23, 59, tzinfo=UTC),
    ) == ()
    assert ledger.get_cash_balances("corporate-actions-account")[0].settled_amount == opening_cash

    paid = ledger.settle_due_dividends(
        "corporate-actions-account",
        as_of=datetime(2026, 12, 30, 9, 0, tzinfo=UTC),
    )
    assert paid == (receivable,)
    assert ledger.get_dividend_receivables("corporate-actions-account") == ()
    assert ledger.get_cash_balances("corporate-actions-account")[0].settled_amount == (
        opening_cash + Decimal("2.50")
    )
    settled_snapshot = _snapshot(
        ledger,
        "dividend-settled",
        datetime(2026, 12, 30, 9, 0, 1, tzinfo=UTC),
    )
    assert settled_snapshot.equity == ex_date_snapshot.equity
    assert settled_snapshot.realized_pnl == ex_date_snapshot.realized_pnl
    assert ledger.settle_due_dividends(
        "corporate-actions-account",
        as_of=datetime(2026, 12, 31, 9, 0, tzinfo=UTC),
    ) == ()
    assert ledger.get_cash_balances("corporate-actions-account")[0].settled_amount == (
        opening_cash + Decimal("2.50")
    )
    assert ledger.verify_audit_chain("corporate-actions-account")


def test_dividend_receivable_survives_sale_before_payment(tmp_path):
    ledger = _ledger(tmp_path)
    _buy_position(ledger)
    ledger.apply_corporate_action(
        "corporate-actions-account", _dividend(), applied_at=EX_DATE_START
    )
    receivable = ledger.get_dividend_receivables("corporate-actions-account")[0]

    sell_time = EX_DATE_START + timedelta(hours=1)
    intent = OrderIntent(
        intent_id="dividend-test-sell-intent",
        proposal=TradeProposal(
            instrument_id="ABC",
            asset_class=AssetClass.EQUITY,
            side=Side.SELL,
            transaction_kind=TransactionKind.SPOT,
            cash_funded=True,
            ownership_confirmed=True,
            possession_confirmed=True,
        ),
        quantity=Decimal("2"),
        quote_currency="USD",
        strategy_id="corporate-actions-test",
        strategy_version="1",
        proposed_at=sell_time,
        reference_price=Decimal("100"),
    )
    order = PaperOrder(
        order_id="dividend-test-sell-order",
        intent=intent,
        status=PaperOrderStatus.PENDING_REVIEW,
        submitted_at=sell_time,
        updated_at=sell_time,
    )
    ledger.record_order("corporate-actions-account", order)
    evaluated_at = sell_time + timedelta(seconds=1)
    gate = PreTradeDecision(
        decision_id="dividend-test-sell-gate",
        intent_id=intent.intent_id,
        evaluated_at=evaluated_at,
        compliance_decision=ComplianceDecision(
            True, "policy_checks_passed", "Test only.", "test-policy", True
        ),
        risk_decision=RiskDecision(
            "dividend-test-sell-risk",
            intent.intent_id,
            RiskOutcome.APPROVED,
            evaluated_at,
            "test-risk",
            ("test_fixture_only",),
            (),
            "Test only.",
        ),
        review=_review(),
        allowed=True,
        intent_fingerprint=order_intent_fingerprint(intent),
    )
    ledger.record_pretrade_decision(
        "corporate-actions-account", order.order_id, gate
    )
    accepted = PaperOrder(
        order_id=order.order_id,
        intent=intent,
        status=PaperOrderStatus.ACCEPTED,
        submitted_at=sell_time,
        updated_at=evaluated_at + timedelta(seconds=1),
    )
    ledger.record_order("corporate-actions-account", accepted)
    ledger.apply_fill(
        "corporate-actions-account",
        PaperFill(
            "dividend-test-sell-fill",
            order.order_id,
            intent.intent_id,
            "ABC",
            Side.SELL,
            Decimal("2"),
            Decimal("110"),
            "USD",
            Decimal("0"),
            "USD",
            Decimal("0"),
            evaluated_at + timedelta(seconds=1),
        ),
    )
    assert ledger.get_positions("corporate-actions-account") == ()
    assert ledger.get_dividend_receivables("corporate-actions-account") == (receivable,)
    paid = ledger.settle_due_dividends(
        "corporate-actions-account",
        as_of=datetime(2026, 12, 30, 9, 0, tzinfo=UTC),
    )
    assert paid == (receivable,)


def test_dividend_currency_mismatch_rolls_back_and_unsupported_action_is_blocked(tmp_path):
    ledger = _ledger(tmp_path)
    _buy_position(ledger)
    with pytest.raises(LedgerError, match="currency must match"):
        ledger.apply_corporate_action(
            "corporate-actions-account",
            _dividend(currency="EUR"),
            applied_at=EX_DATE_START,
        )
    with pytest.raises(LedgerError, match="unsupported corporate action"):
        ledger.apply_corporate_action(
            "corporate-actions-account",
            UnsupportedCorporateAction(
                event_id="rights-issue-1",
                instrument_id="ABC",
                action_type="rights_issue",
                effective_date=EX_DATE,
                source="test-provider",
                source_revision="revision-1",
            ),
            applied_at=EX_DATE_START,
        )
    # The failed action left no event identity behind; a corrected payload can be applied.
    assert ledger.apply_corporate_action(
        "corporate-actions-account",
        _dividend(),
        applied_at=EX_DATE_START,
    )


def test_corporate_action_requires_correct_ex_date_and_pre_ex_date_processing(tmp_path):
    ledger = _ledger(tmp_path)
    _buy_position(ledger)
    with pytest.raises(ValueError, match="event ex_date"):
        ledger.apply_corporate_action(
            "corporate-actions-account",
            _split(),
            applied_at=EX_DATE_START + timedelta(days=1),
        )

    # A mark already recorded on the ex-date means the action arrived too late.
    # Use a separate ledger so the failed first attempt leaves no changes.
    ledger.mark_to_market(
        "corporate-actions-account",
        "ABC",
        price=Decimal("101"),
        marked_at=EX_DATE_START,
    )
    with pytest.raises(LedgerError, match="before fills or marks"):
        ledger.apply_corporate_action(
            "corporate-actions-account",
            _split(),
            applied_at=EX_DATE_START,
        )


def test_corporate_action_tables_and_receivable_are_append_only(tmp_path):
    ledger = _ledger(tmp_path)
    _buy_position(ledger)
    ledger.apply_corporate_action(
        "corporate-actions-account", _dividend(), applied_at=EX_DATE_START
    )
    ledger.settle_due_dividends(
        "corporate-actions-account",
        as_of=datetime(2026, 12, 30, 9, 0, tzinfo=UTC),
    )
    with sqlite3.connect(ledger.database_path) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="corporate actions are append-only"):
            connection.execute(
                "UPDATE corporate_actions SET payload_json = '{}' WHERE event_id = 'dividend-2026-12'"
            )
        with pytest.raises(sqlite3.IntegrityError, match="dividend receivables are append-only"):
            connection.execute(
                "DELETE FROM dividend_receivables WHERE event_id = 'dividend-2026-12'"
            )
        with pytest.raises(sqlite3.IntegrityError, match="dividend payments are append-only"):
            connection.execute(
                "DELETE FROM dividend_payments WHERE event_id = 'dividend-2026-12'"
            )
