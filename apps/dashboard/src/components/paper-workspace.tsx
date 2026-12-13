"use client";

import { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Clock3,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Wallet
} from "lucide-react";
import { EmptyState, Panel, StatusChip } from "@/components/atlas-ui";

type CashBalance = {
  currency: string;
  settled: string;
  reserved: string;
  available: string;
};

type Position = {
  instrument_id: string;
  asset_class: string;
  quantity: string;
  average_entry_price: string;
  mark_price: string;
  quote_currency: string;
  market_value: string;
  unrealized_pnl: string;
  marked_at: string;
};

type PaperOrder = {
  order_id: string;
  intent_id: string;
  instrument_id: string;
  asset_class: string;
  side: string;
  transaction_kind: string;
  quantity: string;
  quote_currency: string;
  reference_price: string | null;
  strategy_id: string;
  strategy_version: string;
  submitted_at: string;
  updated_at: string;
  status: string;
  filled_quantity: string;
  average_fill_price: string | null;
  rejection_code: string | null;
  pretrade_allowed: boolean | null;
  risk_outcome: string;
  risk_rejection_codes: string[];
  shariah_passed: boolean | null;
  shariah_review_status: string;
  pretrade_rejection_code: string | null;
};

type PaperDashboard = {
  schema_version: "atlas.paper-dashboard.v1";
  generated_at: string;
  paper_only: true;
  execution_enabled: false;
  account_id: string;
  base_currency: string;
  audit_chain_valid: boolean;
  snapshot: {
    captured_at: string;
    equity: string;
    gross_exposure: string;
    realized_pnl: string;
    unrealized_pnl: string;
  };
  cash_balances: CashBalance[];
  positions: Position[];
  orders: PaperOrder[];
  fill_count: number;
  notice: string;
};

type ApiResponse =
  | { status: "available"; dashboard: PaperDashboard }
  | { status: "not_generated" | "unavailable" | "invalid_snapshot"; message?: string }
  | { status: "loading" };

function formatDate(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? "Unknown time"
    : date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function formatAmount(value: string, currency: string, options?: { compact?: boolean }): string {
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "—";
  try {
    return new Intl.NumberFormat(undefined, {
      style: "currency",
      currency,
      maximumFractionDigits: 2,
      notation: options?.compact ? "compact" : "standard"
    }).format(amount);
  } catch {
    return amount.toLocaleString(undefined, { maximumFractionDigits: 2 }) + " " + currency;
  }
}

function formatQuantity(value: string): string {
  const amount = Number(value);
  return Number.isFinite(amount)
    ? amount.toLocaleString(undefined, { maximumFractionDigits: 8 })
    : "—";
}

function orderStatusLabel(status: string): string {
  return status.replaceAll("_", " ").replace(/^./, (letter) => letter.toUpperCase());
}

function GateState({ order }: { order: PaperOrder }) {
  if (order.pretrade_allowed === true) {
    return <StatusChip tone="success"><CheckCircle2 size={12} /> Both checks passed</StatusChip>;
  }
  if (order.pretrade_allowed === false) {
    return <StatusChip tone="danger"><ShieldAlert size={12} /> Rejected</StatusChip>;
  }
  return <StatusChip tone="warning"><Clock3 size={12} /> Not evaluated</StatusChip>;
}

function OrderTable({ orders }: { orders: PaperOrder[] }) {
  if (orders.length === 0) {
    return (
      <EmptyState
        icon={Wallet}
        title="No paper orders recorded"
        description="Generate a strategy proposal from a validated dataset. New proposals are recorded as pending review, not executed."
      />
    );
  }

  return (
    <div className="paper-table-wrap">
      <table className="paper-table">
        <thead>
          <tr>
            <th>Instrument</th>
            <th>Side</th>
            <th>Quantity</th>
            <th>Reference</th>
            <th>Order state</th>
            <th>Independent gates</th>
            <th>Updated</th>
          </tr>
        </thead>
        <tbody>
          {orders.map((order) => (
            <tr key={order.order_id}>
              <td>
                <strong>{order.instrument_id}</strong>
                <span>{order.asset_class} · {order.strategy_id} {order.strategy_version}</span>
              </td>
              <td>
                <StatusChip tone={order.side === "buy" ? "neutral" : "warning"}>
                  {order.side.toUpperCase()}
                </StatusChip>
              </td>
              <td className="paper-numeric">{formatQuantity(order.quantity)}</td>
              <td className="paper-numeric">
                {order.reference_price === null
                  ? "—"
                  : formatAmount(order.reference_price, order.quote_currency)}
              </td>
              <td><StatusChip tone={order.status === "rejected" ? "danger" : order.status === "pending_review" ? "warning" : "neutral"}>{orderStatusLabel(order.status)}</StatusChip></td>
              <td>
                <div className="paper-gate-stack">
                  <GateState order={order} />
                  <span>
                    Risk: {order.risk_outcome === "not_evaluated" ? "not evaluated" : order.risk_outcome}
                    {" · "}
                    Shariah: {order.shariah_review_status.replaceAll("_", " ")}
                  </span>
                </div>
              </td>
              <td><span className="paper-date">{formatDate(order.updated_at)}</span></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function PaperWorkspace({ localMode }: { localMode: boolean }) {
  const [response, setResponse] = useState<ApiResponse>(() =>
    localMode
      ? { status: "loading" }
      : { status: "unavailable", message: "Local paper account records are disabled outside development." }
  );

  const fetchDashboard = useCallback(async (signal?: AbortSignal) => {
    try {
      const result = await fetch("/api/paper", { cache: "no-store", signal });
      if (!result.ok) {
        return {
          status: "unavailable" as const,
          message: "The local paper dashboard snapshot could not be loaded."
        };
      }
      return await result.json() as ApiResponse;
    } catch (error) {
      return {
        status: "unavailable" as const,
        message: error instanceof Error && error.name === "AbortError"
          ? "The paper dashboard request was cancelled."
          : "Could not reach the local paper dashboard snapshot."
      };
    }
  }, []);

  useEffect(() => {
    if (!localMode) return;
    const controller = new AbortController();
    void fetchDashboard(controller.signal).then((payload) => {
      if (!controller.signal.aborted) setResponse(payload);
    });
    return () => controller.abort();
  }, [localMode, fetchDashboard]);

  const refresh = () => {
    setResponse({ status: "loading" });
    void fetchDashboard().then(setResponse);
  };

  if (!localMode) {
    return (
      <section className="paper-empty-state">
        <ShieldAlert size={20} />
        <h2>Local paper account view disabled</h2>
        <p>Paper ledger snapshots are not served by production deployments. Authenticated, role-aware read access is required before exposing private account data.</p>
        <StatusChip tone="neutral">Local development only</StatusChip>
      </section>
    );
  }

  if (response.status === "loading") {
    return <div className="inventory-state" role="status">Loading local paper account snapshot…</div>;
  }

  if (response.status !== "available") {
    return (
      <section className="paper-empty-state">
        <Wallet size={20} />
        <h2>{response.status === "not_generated" ? "No dashboard snapshot generated" : "Paper dashboard unavailable"}</h2>
        <p>{response.message ?? "Export the paper account from the Atlas CLI and refresh this page."}</p>
        <code>atlas paper dashboard-export --database .atlas/paper.sqlite --account-id research-demo</code>
        <button type="button" className="inventory-refresh" onClick={refresh}>
          <RefreshCw size={14} /> Check again
        </button>
      </section>
    );
  }

  const dashboard = response.dashboard;
  const base = dashboard.base_currency;

  return (
    <div className="paper-workspace">
      <section className="paper-boundary">
        <div className="paper-boundary-main">
          <div className="paper-boundary-icon"><ShieldCheck size={17} /></div>
          <div>
            <strong>Paper account · no live execution</strong>
            <p>{dashboard.notice}</p>
          </div>
        </div>
        <div className="paper-boundary-meta">
          <StatusChip tone="neutral">Execution disabled</StatusChip>
          <StatusChip tone={dashboard.audit_chain_valid ? "success" : "danger"}>
            {dashboard.audit_chain_valid ? "Audit chain verified" : "Audit chain invalid"}
          </StatusChip>
        </div>
      </section>

      <div className="paper-workspace-heading">
        <div>
          <div className="dataset-section-kicker">Account / {dashboard.account_id}</div>
          <h2>Paper portfolio</h2>
          <p>Snapshot generated {formatDate(dashboard.generated_at)} · {base} base currency</p>
        </div>
        <button type="button" className="inventory-refresh" onClick={refresh}>
          <RefreshCw size={14} /> Refresh snapshot
        </button>
      </div>

      <section className="paper-summary-grid" aria-label="Paper portfolio summary">
        <article className="paper-summary-card">
          <span>Portfolio equity</span>
          <strong>{formatAmount(dashboard.snapshot.equity, base, { compact: true })}</strong>
          <small>Cash plus marked positions</small>
        </article>
        <article className="paper-summary-card">
          <span>Gross exposure</span>
          <strong>{formatAmount(dashboard.snapshot.gross_exposure, base, { compact: true })}</strong>
          <small>Marked long positions</small>
        </article>
        <article className="paper-summary-card">
          <span>Realised P&amp;L</span>
          <strong>{formatAmount(dashboard.snapshot.realized_pnl, base, { compact: true })}</strong>
          <small>Recorded simulated sells</small>
        </article>
        <article className="paper-summary-card">
          <span>Unrealised P&amp;L</span>
          <strong>{formatAmount(dashboard.snapshot.unrealized_pnl, base, { compact: true })}</strong>
          <small>Based on latest saved marks</small>
        </article>
      </section>

      <div className="paper-main-grid">
        <Panel title="Open and recent positions" subtitle="Values are local ledger marks, not executable prices.">
          {dashboard.positions.length === 0 ? (
            <EmptyState icon={Wallet} title="No holdings" description="A position will appear here only after an approved paper order receives a simulated fill." />
          ) : (
            <div className="paper-table-wrap">
              <table className="paper-table">
                <thead><tr><th>Instrument</th><th>Quantity</th><th>Average entry</th><th>Mark</th><th>Market value</th><th>Unrealised P&amp;L</th></tr></thead>
                <tbody>
                  {dashboard.positions.map((position) => (
                    <tr key={position.instrument_id}>
                      <td><strong>{position.instrument_id}</strong><span>{position.asset_class}</span></td>
                      <td className="paper-numeric">{formatQuantity(position.quantity)}</td>
                      <td className="paper-numeric">{formatAmount(position.average_entry_price, position.quote_currency)}</td>
                      <td className="paper-numeric">{formatAmount(position.mark_price, position.quote_currency)}</td>
                      <td className="paper-numeric">{formatAmount(position.market_value, position.quote_currency)}</td>
                      <td className="paper-numeric">{formatAmount(position.unrealized_pnl, position.quote_currency)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Panel>

        <Panel title="Cash balances" subtitle="Available cash excludes any recorded reservations.">
          {dashboard.cash_balances.length === 0 ? (
            <EmptyState icon={Wallet} title="No cash balance" description="The selected paper account has no recorded cash balance." />
          ) : (
            <div className="paper-cash-list">
              {dashboard.cash_balances.map((balance) => (
                <div className="paper-cash-row" key={balance.currency}>
                  <div><strong>{balance.currency}</strong><span>Settled {formatAmount(balance.settled, balance.currency)}</span></div>
                  <div><strong>{formatAmount(balance.available, balance.currency)}</strong><span>Available</span></div>
                </div>
              ))}
            </div>
          )}
          <div className="paper-fill-count">
            <span>Simulated fills recorded</span>
            <strong>{dashboard.fill_count.toLocaleString()}</strong>
          </div>
        </Panel>
      </div>

      <Panel title="Paper order history" subtitle="Orders remain pending until both independent checks are recorded. This dashboard cannot approve or execute orders.">
        <OrderTable orders={dashboard.orders} />
      </Panel>

      <div className="paper-footnote">
        <AlertTriangle size={14} />
        A valid local audit hash chain is an integrity check, not tamper-proof external audit storage. The paper ledger is not connected to a broker or exchange account.
      </div>
    </div>
  );
}
