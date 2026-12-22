"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  AlertTriangle,
  ArrowDownRight,
  CheckCircle2,
  Clock3,
  FileCheck2,
  FlaskConical,
  RefreshCw,
  Search,
  ShieldAlert,
  X
} from "lucide-react";
import { StatusChip } from "@/components/atlas-ui";
import { EquityAnalyticsCharts, type EquityCurvePoint } from "@/components/equity-analytics-charts";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { DataTable, type DataTableColumn } from "@/components/ui/data-table";

type MetricMap = Record<string, number | string | null>;

type RunSummary = {
  run_id: string;
  created_at: string;
  command: "backtest" | "train-lightgbm" | "walk-forward-lightgbm" | "paper-simulate" | "portfolio-backtest";
  experiment: string;
  status: string;
  instrument_id: string;
  asset_class: string;
  dataset_file: string;
  dataset_sha256: string | null;
  observation_count: number;
  manifest_status: string;
  data_rights_status: string;
  summary: MetricMap;
  base_currency?: string | null;
  open_position_count?: number | null;
  reserved_cash_currency_count?: number | null;
};

type RunListResponse =
  | {
      status: "available";
      generated_at: string;
      run_count: number;
      truncated: boolean;
      invalid_artifacts: number;
      runs: RunSummary[];
    }
  | { status: "not_generated" | "unavailable"; message?: string };

type SingleInstrumentRunRecord = {
  schema_version: "atlas.experiment-run.v1";
  run_id: string;
  created_at: string;
  command: Exclude<RunSummary["command"], "portfolio-backtest">;
  experiment: string;
  status: string;
  code_revision: string | null;
  dataset: {
    file_name: string;
    sha256: string;
    observations: number;
    instrument_id: string;
    asset_class: string;
    venue: string;
    timeframe: string;
    currency: string;
    source: string;
    adjustment: string;
    start_timestamp: string;
    end_timestamp: string;
    manifest_status: string;
    manifest_sha256: string | null;
    manifest_provider: string | null;
    data_rights_status: string;
  };
  config: Record<string, unknown>;
  summary: MetricMap;
  result: Record<string, unknown>;
};

type PortfolioRunRecord = {
  schema_version: "atlas.portfolio-experiment-run.v1";
  run_id: string;
  created_at: string;
  command: "portfolio-backtest";
  status: string;
  code_revision: string | null;
  datasets: Record<string, unknown>[];
  config: Record<string, unknown>;
  summary: MetricMap;
  result: Record<string, unknown>;
};

type RunRecord = SingleInstrumentRunRecord | PortfolioRunRecord;

type RunDetailResponse =
  | { status: "available"; run: RunRecord }
  | { status: "unavailable" | "invalid_artifact"; message?: string };

const commandLabels: Record<RunSummary["command"], string> = {
  backtest: "Baseline backtest",
  "train-lightgbm": "LightGBM training run",
  "walk-forward-lightgbm": "Walk-forward",
  "paper-simulate": "Paper simulation",
  "portfolio-backtest": "Portfolio backtest"
};

const metricLabels: Record<string, string> = {
  total_return: "Total return",
  annualized_return: "Annualised return",
  annualized_volatility: "Annualised volatility",
  zero_hurdle_sharpe: "Zero-hurdle Sharpe",
  max_drawdown: "Maximum drawdown",
  total_turnover: "Total turnover",
  average_exposure: "Average exposure",
  average_gross_exposure: "Average gross exposure",
  average_cash_weight: "Average cash weight",
  rebalance_count: "Rebalance count",
  total_transaction_cost: "Transaction costs",
  periods: "Evaluation periods",
  benchmark_total_return: "Benchmark total return",
  benchmark_max_drawdown: "Benchmark max drawdown",
  accuracy_at_0_5: "Accuracy at 0.5 threshold",
  log_loss: "Log loss",
  brier_score: "Brier score",
  positive_rate: "Positive label rate",
  predicted_up_rate: "Predicted up rate",
  baseline_accuracy: "Baseline accuracy",
  baseline_log_loss: "Baseline log loss",
  fold_count: "Walk-forward folds",
  out_of_sample_samples: "Out-of-sample samples",
  ending_equity: "Ending equity",
  realized_pnl: "Realized P&L",
  unrealized_pnl: "Unrealized P&L",
  gross_exposure: "Gross exposure",
  accepted_orders: "Accepted orders",
  rejected_orders: "Rejected orders",
  filled_orders: "Filled orders",
  fill_count: "Simulated fills"
};

const percentageMetrics = new Set([
  "total_return",
  "annualized_return",
  "annualized_volatility",
  "max_drawdown",
  "average_exposure",
  "average_gross_exposure",
  "average_cash_weight",
  "positive_rate",
  "predicted_up_rate",
  "accuracy_at_0_5",
  "baseline_accuracy"
]);

function asRecord(value: unknown): Record<string, unknown> {
  return typeof value === "object" && value !== null
    ? value as Record<string, unknown>
    : {};
}

function parseEquityCurve(value: unknown): EquityCurvePoint[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((entry) => {
    const point = asRecord(entry);
    if (
      typeof point.timestamp !== "string" ||
      typeof point.equity !== "number" ||
      !Number.isFinite(point.equity) ||
      typeof point.drawdown !== "number" ||
      !Number.isFinite(point.drawdown) ||
      point.drawdown < 0
    ) {
      return [];
    }
    return [{
      timestamp: point.timestamp,
      equity: point.equity,
      drawdown: point.drawdown
    }];
  });
}

function formatDate(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? "Unknown date"
    : date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function formatMetric(key: string, value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "string") return value;
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  if (percentageMetrics.has(key)) return (value * 100).toFixed(2) + "%";
  if (key === "periods" || key === "fold_count" || key === "out_of_sample_samples" || key === "rebalance_count") {
    return value.toLocaleString();
  }
  return value.toFixed(3);
}

function metricLabel(key: string): string {
  return metricLabels[key] ?? key.replaceAll("_", " ").replace(/^./, (letter) => letter.toUpperCase());
}

function primaryMetric(run: RunSummary): { label: string; value: string } {
  const key = run.command === "backtest" || run.command === "paper-simulate" ||
    run.command === "portfolio-backtest"
    ? "total_return"
    : "accuracy_at_0_5";
  const value = run.summary[key];
  return { label: metricLabel(key), value: formatMetric(key, value) };
}

function MetricTiles({ summary }: { summary: MetricMap }) {
  const keys = Object.keys(summary).filter((key) => summary[key] !== null).slice(0, 4);
  if (keys.length === 0) return null;
  return (
    <div className="experiment-metric-tiles">
      {keys.map((key) => (
        <div className="experiment-metric-tile" key={key}>
          <span>{metricLabel(key)}</span>
          <strong>{formatMetric(key, summary[key])}</strong>
        </div>
      ))}
    </div>
  );
}

function MetricComparison({
  title,
  modelLabel,
  model,
  baselineLabel,
  baseline
}: {
  title: string;
  modelLabel: string;
  model: Record<string, unknown>;
  baselineLabel: string;
  baseline: Record<string, unknown>;
}) {
  const keys = Object.keys(model).filter((key) => typeof model[key] === "number");
  if (keys.length === 0) return null;
  return (
    <section className="experiment-detail-section">
      <h4>{title}</h4>
      <div className="experiment-metric-table-wrap">
        <table className="experiment-metric-table">
          <thead>
            <tr><th>Metric</th><th>{modelLabel}</th><th>{baselineLabel}</th></tr>
          </thead>
          <tbody>
            {keys.map((key) => {
              const baselineKey = key === "accuracy_at_0_5" && baseline.accuracy !== undefined
                ? "accuracy"
                : key;
              return (
                <tr key={key}>
                  <td>{metricLabel(key)}</td>
                  <td>{formatMetric(key, model[key])}</td>
                  <td>{formatMetric(key, baseline[baselineKey])}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function ConfigurationList({ config }: { config: Record<string, unknown> }) {
  const entries = Object.entries(config).filter(([, value]) =>
    value === null || ["string", "number", "boolean"].includes(typeof value)
  );
  if (entries.length === 0) return null;
  return (
    <section className="experiment-detail-section">
      <h4>Configuration and assumptions</h4>
      <dl className="experiment-config-grid">
        {entries.map(([key, value]) => (
          <div key={key}>
            <dt>{metricLabel(key)}</dt>
            <dd>{value === null ? "Not set" : String(value)}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

function FoldTable({ folds }: { folds: unknown[] }) {
  const rows = folds.map(asRecord);
  if (rows.length === 0) return null;
  return (
    <section className="experiment-detail-section">
      <h4>Walk-forward fold diagnostics</h4>
      <div className="experiment-metric-table-wrap">
        <table className="experiment-metric-table">
          <thead>
            <tr>
              <th>Fold</th>
              <th>Train</th>
              <th>Validation</th>
              <th>Test</th>
              <th>Test accuracy</th>
              <th>Test log loss</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((fold, index) => {
              const model = asRecord(fold.lightgbm_metrics);
              return (
                <tr key={String(fold.fold ?? index + 1)}>
                  <td>{String(fold.fold ?? index + 1)}</td>
                  <td>{formatMetric("out_of_sample_samples", fold.train_samples)}</td>
                  <td>{formatMetric("out_of_sample_samples", fold.validation_samples)}</td>
                  <td>{formatMetric("out_of_sample_samples", fold.test_samples)}</td>
                  <td>{formatMetric("accuracy_at_0_5", model.accuracy_at_0_5)}</td>
                  <td>{formatMetric("log_loss", model.log_loss)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function subtractDecimalAmounts(totalValue: unknown, reservedValue: unknown): string {
  const parse = (value: unknown) => {
    const raw = typeof value === "number" ? String(value) : typeof value === "string" ? value.trim() : "";
    const match = /^(\d+)(?:\.(\d+))?$/.exec(raw);
    return match ? { whole: match[1], fraction: match[2] ?? "" } : null;
  };
  const total = parse(totalValue);
  const reserved = parse(reservedValue);
  if (!total || !reserved) return "—";
  const scale = Math.max(total.fraction.length, reserved.fraction.length);
  const toDigits = (value: { whole: string; fraction: string }) =>
    (value.whole + value.fraction.padEnd(scale, "0")).replace(/^0+(?=\d)/, "");
  const left = toDigits(total);
  const right = toDigits(reserved);
  const length = Math.max(left.length, right.length);
  const normalizedLeft = left.padStart(length, "0");
  const normalizedRight = right.padStart(length, "0");
  if (normalizedLeft < normalizedRight) return "—";

  let borrow = 0;
  const digits: string[] = [];
  for (let index = length - 1; index >= 0; index -= 1) {
    let digit = Number(normalizedLeft[index]) - Number(normalizedRight[index]) - borrow;
    borrow = digit < 0 ? 1 : 0;
    if (digit < 0) digit += 10;
    digits.push(String(digit));
  }
  const result = digits.reverse().join("").replace(/^0+(?=\d)/, "") || "0";
  if (scale === 0) return result;
  const padded = result.padStart(scale + 1, "0");
  const whole = padded.slice(0, -scale);
  const fraction = padded.slice(-scale).replace(/0+$/, "");
  return fraction ? whole + "." + fraction : whole;
}

function PaperSimulationDetail({ result }: { result: Record<string, unknown> }) {
  const portfolio = asRecord(result.portfolio);
  const finalSnapshot = asRecord(result.final_snapshot);
  const cashBalances = Array.isArray(finalSnapshot.cash_balances)
    ? finalSnapshot.cash_balances.map(asRecord)
    : [];
  const positions = Array.isArray(finalSnapshot.positions)
    ? finalSnapshot.positions.map(asRecord)
    : [];
  const fills = Array.isArray(result.fills) ? result.fills.map(asRecord) : [];
  const decisions = Array.isArray(result.pretrade_decisions)
    ? result.pretrade_decisions.map(asRecord)
    : [];

  return (
    <>
      <section className="experiment-detail-section">
        <h4>Paper portfolio outcome</h4>
        <p className="experiment-local-note">
          These figures come from the saved local paper ledger replay. They are simulated values, not a broker account or live performance.
        </p>
        <div className="experiment-record-grid">
          <div><span>Ending equity</span><strong>{formatMetric("ending_equity", portfolio.ending_equity)}</strong></div>
          <div><span>Realized P&L</span><strong>{formatMetric("realized_pnl", portfolio.realized_pnl)}</strong></div>
          <div><span>Unrealized P&L</span><strong>{formatMetric("unrealized_pnl", portfolio.unrealized_pnl)}</strong></div>
          <div><span>Gross exposure</span><strong>{formatMetric("gross_exposure", portfolio.gross_exposure)}</strong></div>
          <div><span>Simulated fills</span><strong>{String(portfolio.fill_count ?? 0)}</strong></div>
          <div><span>Base currency</span><strong>{String(finalSnapshot.base_currency ?? "—")}</strong></div>
          <div><span>Audit chain</span><strong>{result.audit_chain_verified === true ? "Verified" : "Not verified"}</strong></div>
        </div>
      </section>

      <section className="experiment-detail-section">
        <h4>Cash balances and reservations</h4>
        <p className="experiment-local-note">
          Available cash is calculated per currency as settled funds less amounts reserved for accepted paper orders. Currency balances are not combined.
        </p>
        {cashBalances.length > 0 ? (
          <div className="experiment-metric-table-wrap">
            <table className="experiment-metric-table">
              <thead><tr><th>Currency</th><th>Settled</th><th>Reserved</th><th>Available</th></tr></thead>
              <tbody>
                {cashBalances.map((cash, index) => (
                  <tr key={"cash-" + index}>
                    <td><strong>{String(cash.currency ?? "Unknown")}</strong></td>
                    <td>{String(cash.settled_amount ?? "—")}</td>
                    <td>{String(cash.reserved_amount ?? "0")}</td>
                    <td>{subtractDecimalAmounts(cash.settled_amount, cash.reserved_amount ?? "0")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="experiment-empty-inline">No cash balance records are present in this saved snapshot.</p>
        )}
      </section>

      <section className="experiment-detail-section">
        <h4>Open positions</h4>
        {positions.length > 0 ? (
          <div className="experiment-metric-table-wrap">
            <table className="experiment-metric-table">
              <thead><tr><th>Instrument</th><th>Asset class</th><th>Quantity</th><th>Average entry</th><th>Mark price</th><th>Quote currency</th><th>Marked at</th></tr></thead>
              <tbody>
                {positions.map((position, index) => (
                  <tr key={"position-" + index}>
                    <td><strong>{String(position.instrument_id ?? "Unknown")}</strong></td>
                    <td>{String(position.asset_class ?? "Unknown")}</td>
                    <td>{String(position.quantity ?? "—")}</td>
                    <td>{String(position.average_entry_price ?? "—")}</td>
                    <td>{String(position.mark_price ?? "—")}</td>
                    <td>{String(position.quote_currency ?? "—")}</td>
                    <td>{typeof position.marked_at === "string" ? formatDate(position.marked_at) : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="experiment-empty-inline">No open positions are present in this saved snapshot.</p>
        )}
      </section>

      <section className="experiment-detail-section">
        <h4>Simulated fills</h4>
        <div className="experiment-metric-table-wrap">
          <table className="experiment-metric-table">
            <thead><tr><th>Time</th><th>Side</th><th>Instrument</th><th>Quantity</th><th>Price</th><th>Fee</th></tr></thead>
            <tbody>
              {fills.map((fill, index) => (
                <tr key={String(fill.fill_id ?? index)}>
                  <td>{typeof fill.filled_at === "string" ? formatDate(fill.filled_at) : "Unknown"}</td>
                  <td>{String(fill.side ?? "Unknown")}</td>
                  <td>{String(fill.instrument_id ?? "Unknown")}</td>
                  <td>{String(fill.quantity ?? "—")}</td>
                  <td>{String(fill.price ?? "—")}</td>
                  <td>{String(fill.fee_amount ?? "—")} {String(fill.fee_currency ?? "")}</td>
                </tr>
              ))}
              {fills.length === 0 ? <tr><td colSpan={6}>No simulated fills were generated.</td></tr> : null}
            </tbody>
          </table>
        </div>
      </section>

      <section className="experiment-detail-section">
        <h4>Pre-trade decisions</h4>
        <div className="experiment-metric-table-wrap">
          <table className="experiment-metric-table">
            <thead><tr><th>Time</th><th>Instrument</th><th>Decision</th><th>Eligibility result</th><th>Risk result</th><th>Reason</th></tr></thead>
            <tbody>
              {decisions.map((decision, index) => {
                const compliance = asRecord(decision.compliance);
                const risk = asRecord(decision.risk);
                const rejectionCodes = Array.isArray(risk.rejection_codes)
                  ? risk.rejection_codes.map(String).join(", ")
                  : "";
                const reason = decision.rejection_code ?? compliance.code ?? rejectionCodes ?? "—";
                return (
                  <tr key={String(decision.decision_id ?? index)}>
                    <td>{typeof decision.evaluated_at === "string" ? formatDate(decision.evaluated_at) : "Unknown"}</td>
                    <td>{String(asRecord(decision.review).instrument_id ?? "—")}</td>
                    <td>{decision.allowed === true ? "Allowed for paper" : "Blocked"}</td>
                    <td>{compliance.policy_checks_passed === true ? "Passed" : String(compliance.code ?? "Blocked")}</td>
                    <td>{String(risk.outcome ?? "Unknown")}</td>
                    <td>{String(reason)}</td>
                  </tr>
                );
              })}
              {decisions.length === 0 ? <tr><td colSpan={6}>No pre-trade decisions recorded.</td></tr> : null}
            </tbody>
          </table>
        </div>
      </section>
    </>
  );
}

function PortfolioRunDetail({ run }: { run: PortfolioRunRecord }) {
  const result = asRecord(run.result);
  const portfolio = asRecord(result.portfolio);
  const alignment = asRecord(portfolio.alignment);
  const weights = asRecord(portfolio.weights);
  const equityCurve = Array.isArray(portfolio.equity_curve)
    ? portfolio.equity_curve.map(asRecord).slice(-15)
    : [];
  const equityCurveSourcePoints = typeof portfolio.equity_curve_source_points === "number"
    ? portfolio.equity_curve_source_points
    : equityCurve.length;
  const totalInputs = run.datasets.length;
  const cashWeight = portfolio.cash_weight;

  return (
    <section className="experiment-detail">
      <div className="experiment-detail-heading">
        <div>
          <div className="dataset-section-kicker">Run detail</div>
          <h3>Multi-asset portfolio baseline</h3>
          <p>{run.run_id} · {formatDate(run.created_at)}</p>
        </div>
        <StatusChip tone="neutral">{commandLabels[run.command]}</StatusChip>
      </div>

      {typeof result.notice === "string" ? (
        <div className="experiment-notice"><ShieldAlert size={15} />{result.notice}</div>
      ) : null}

      <MetricTiles summary={run.summary} />

      <div className="experiment-record-grid">
        <div><span>Instruments</span><strong>{totalInputs}</strong></div>
        <div><span>Shared observations</span><strong>{String(alignment.common_timestamps ?? 0)}</strong></div>
        <div><span>Coverage start</span><strong>{formatDate(String(alignment.start_timestamp ?? ""))}</strong></div>
        <div><span>Coverage end</span><strong>{formatDate(String(alignment.end_timestamp ?? ""))}</strong></div>
        <div><span>Quote currency</span><strong>{String(portfolio.currency ?? "Unknown")}</strong></div>
        <div><span>Bar timeframe</span><strong>{String(portfolio.timeframe ?? "Unknown")}</strong></div>
        <div><span>Code revision</span><strong>{run.code_revision ?? "Not recorded"}</strong></div>
        <div><span>Alignment policy</span><strong>{String(alignment.method ?? "Not recorded")}</strong></div>
        <div><span>Execution model</span><strong>{String(result.execution_model ?? "Not recorded")}</strong></div>
      </div>

      <section className="experiment-detail-section">
        <h4>Input datasets and provenance</h4>
        <p className="experiment-local-note">
          Each input is identified independently. Embedded Parquet provenance remains a metadata claim, not an authenticated provider attestation.
        </p>
        <div className="experiment-metric-table-wrap">
          <table className="experiment-metric-table">
            <thead>
              <tr><th>Instrument</th><th>Dataset</th><th>Coverage</th><th>Format / rows</th><th>Adjustment</th><th>Manifest</th><th>Data rights</th><th>SHA-256</th></tr>
            </thead>
            <tbody>
              {run.datasets.map((item, index) => (
                <tr key={String(item.instrument_id ?? index)}>
                  <td>{String(item.instrument_id ?? "Unknown")}</td>
                  <td>{String(item.file_name ?? "Unknown")}</td>
                  <td>{formatDate(String(item.start_timestamp ?? ""))} – {formatDate(String(item.end_timestamp ?? ""))}</td>
                  <td>{String(item.format ?? "Unknown")} · {String(item.observations ?? 0)}</td>
                  <td>{String(item.adjustment ?? "Unknown")}</td>
                  <td>{String(item.manifest_status ?? "missing")}</td>
                  <td>{String(item.data_rights_status ?? "unverified")}</td>
                  <td><code>{String(item.sha256 ?? "").slice(0, 12)}…</code></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="experiment-detail-section">
        <h4>Target allocation</h4>
        <div className="experiment-metric-table-wrap">
          <table className="experiment-metric-table">
            <thead><tr><th>Allocation</th><th>Target weight</th><th>Role</th></tr></thead>
            <tbody>
              {Object.entries(weights).map(([instrumentId, weight]) => (
                <tr key={instrumentId}>
                  <td>{instrumentId}</td>
                  <td>{formatMetric("average_gross_exposure", weight)}</td>
                  <td>Long position</td>
                </tr>
              ))}
              <tr>
                <td>Cash</td>
                <td>{formatMetric("average_cash_weight", cashWeight)}</td>
                <td>Uninvested residual; zero return assumed</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <section className="experiment-detail-section">
        <h4>Portfolio equity history</h4>
        <p className="experiment-local-note">
          Showing the latest {equityCurve.length} points from a deterministic sample of {equityCurveSourcePoints.toLocaleString()} full-history observations. Summary metrics use the complete series.
        </p>
        <div className="experiment-metric-table-wrap">
          <table className="experiment-metric-table">
            <thead>
              <tr><th>Timestamp</th><th>Equity</th><th>Period return</th><th>Drawdown</th><th>Exposure</th><th>Turnover</th><th>Transaction cost</th></tr>
            </thead>
            <tbody>
              {equityCurve.map((point, index) => (
                <tr key={String(point.timestamp ?? index)}>
                  <td>{typeof point.timestamp === "string" ? formatDate(point.timestamp) : "Unknown"}</td>
                  <td>{formatMetric("ending_equity", point.equity)}</td>
                  <td>{formatMetric("total_return", point.period_return)}</td>
                  <td>{formatMetric("max_drawdown", point.drawdown)}</td>
                  <td>{formatMetric("average_gross_exposure", point.gross_exposure)}</td>
                  <td>{formatMetric("total_turnover", point.turnover)}</td>
                  <td>{formatMetric("total_transaction_cost", point.transaction_cost)}</td>
                </tr>
              ))}
              {equityCurve.length === 0 ? <tr><td colSpan={7}>No equity-curve points were saved.</td></tr> : null}
            </tbody>
          </table>
        </div>
      </section>

      <ConfigurationList config={run.config} />
      <div className="experiment-boundary">
        <Activity size={14} />
        This is a fixed-weight historical benchmark. It does not perform optimization, FX conversion, an instrument eligibility review or live execution.
      </div>
    </section>
  );
}

function RunDetail({ run }: { run: RunRecord }) {
  if (run.schema_version === "atlas.portfolio-experiment-run.v1") {
    return <PortfolioRunDetail run={run} />;
  }

  const result = asRecord(run.result);
  const strategy = asRecord(result.strategy);
  const strategyMetrics = asRecord(strategy.metrics);
  const benchmark = asRecord(result.buy_and_hold_benchmark);
  const benchmarkMetrics = asRecord(benchmark.metrics);
  const testMetrics = asRecord(result.test_metrics);
  const modelMetrics = asRecord(testMetrics.lightgbm);
  const testBaseline = asRecord(testMetrics.majority_class_baseline);
  const outOfSample = asRecord(result.out_of_sample_metrics);
  const walkForwardModel = asRecord(outOfSample.lightgbm);
  const walkForwardBaseline = asRecord(outOfSample.training_rate_baseline);
  const adjustmentNotes = Array.isArray(result.data_adjustment_notes)
    ? result.data_adjustment_notes.filter((note): note is string => typeof note === "string")
    : [];
  const walkFolds = Array.isArray(result.folds) ? result.folds : [];
  const curveRecord = asRecord(result.equity_curves);
  const strategyCurve = parseEquityCurve(curveRecord.strategy);
  const benchmarkCurve = parseEquityCurve(curveRecord.buy_and_hold);
  const curveSourcePoints = typeof curveRecord.source_points === "number"
    ? curveRecord.source_points
    : run.dataset.observations;
  const curveDisplayPoints = typeof curveRecord.display_points === "number"
    ? curveRecord.display_points
    : strategyCurve.length;

  return (
    <section className="experiment-detail">
      <div className="experiment-detail-heading">
        <div>
          <div className="dataset-section-kicker">Run detail</div>
          <h3>{run.experiment}</h3>
          <p>{run.run_id} · {formatDate(run.created_at)}</p>
        </div>
        <StatusChip tone="neutral">{commandLabels[run.command]}</StatusChip>
      </div>

      {typeof result.notice === "string" ? (
        <div className="experiment-notice"><ShieldAlert size={15} />{result.notice}</div>
      ) : null}

      <div className="experiment-record-grid">
        <div><span>Dataset</span><strong>{run.dataset.file_name}</strong></div>
        <div><span>Instrument</span><strong>{run.dataset.instrument_id}</strong></div>
        <div><span>Coverage</span><strong>{formatDate(run.dataset.start_timestamp)} – {formatDate(run.dataset.end_timestamp)}</strong></div>
        <div><span>Observations</span><strong>{run.dataset.observations.toLocaleString()}</strong></div>
        <div><span>Venue / frequency</span><strong>{run.dataset.venue} · {run.dataset.timeframe}</strong></div>
        <div><span>Adjustment</span><strong>{run.dataset.adjustment}</strong></div>
        <div><span>Source</span><strong>{run.dataset.source}</strong></div>
        <div><span>Code revision</span><strong>{run.code_revision ?? "Not recorded"}</strong></div>
      </div>

      <div className="experiment-integrity">
        <div><FileCheck2 size={14} /> Dataset SHA-256 <code>{run.dataset.sha256}</code></div>
        <div><AlertTriangle size={14} /> Manifest: {run.dataset.manifest_status}</div>
        <div><ShieldAlert size={14} /> Data rights: {run.dataset.data_rights_status}</div>
      </div>

      {adjustmentNotes.map((note, index) => (
        <div className="experiment-warning" key={index}><AlertTriangle size={14} />{note}</div>
      ))}

      <MetricTiles summary={run.summary} />

      {run.command === "backtest" && strategyCurve.length > 1 && benchmarkCurve.length > 1 ? (
        <EquityAnalyticsCharts
          strategy={strategyCurve}
          buyAndHold={benchmarkCurve}
          currency={run.dataset.currency}
          sourcePoints={curveSourcePoints}
          displayPoints={curveDisplayPoints}
        />
      ) : null}
      {run.command === "backtest" && strategyCurve.length <= 1 ? (
        <div className="experiment-chart-empty">
          This saved run predates equity-curve capture. Rerun the backtest to generate chart data.
        </div>
      ) : null}

      {run.command === "backtest" ? (
        <MetricComparison
          title="Strategy versus buy-and-hold"
          modelLabel="Strategy"
          model={strategyMetrics}
          baselineLabel="Buy and hold"
          baseline={benchmarkMetrics}
        />
      ) : null}

      {run.command === "train-lightgbm" ? (
        <MetricComparison
          title="Held-out test metrics"
          modelLabel="LightGBM"
          model={modelMetrics}
          baselineLabel="Majority baseline"
          baseline={testBaseline}
        />
      ) : null}

      {run.command === "walk-forward-lightgbm" ? (
        <>
          <MetricComparison
            title="Pooled out-of-sample metrics"
            modelLabel="LightGBM"
            model={walkForwardModel}
            baselineLabel="Training-rate baseline"
            baseline={walkForwardBaseline}
          />
          <FoldTable folds={walkFolds} />
        </>
      ) : null}

      {run.command === "paper-simulate" ? (
        <PaperSimulationDetail result={result} />
      ) : null}

      <ConfigurationList config={run.config} />
      <div className="experiment-boundary">
        <Activity size={14} />
        Historical research artefact only. It is not a live signal, investment recommendation, instrument approval or transaction instruction.
      </div>
    </section>
  );
}

function ExperimentRunDialog({ run, onClose }: { run: RunRecord; onClose: () => void }) {
  const dialogRef = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (dialog && !dialog.open) dialog.showModal();
  }, []);

  return (
    <dialog
      ref={dialogRef}
      className="experiment-run-dialog"
      aria-labelledby="experiment-run-dialog-title"
      onClose={onClose}
      onClick={(event) => {
        if (event.target === event.currentTarget) event.currentTarget.close();
      }}
    >
      <span id="experiment-run-dialog-title" className="sr-only">Experiment run details</span>
      <div className="experiment-selected-run">
        <button
          type="button"
          className="experiment-dismiss"
          onClick={() => dialogRef.current?.close()}
          aria-label="Close run details"
        >
          <X size={16} aria-hidden="true" />
        </button>
        <RunDetail run={run} />
      </div>
    </dialog>
  );
}

export function ExperimentWorkspace({
  localMode,
  paperOnly = false
}: {
  localMode: boolean;
  paperOnly?: boolean;
}) {
  const [response, setResponse] = useState<RunListResponse | { status: "loading" }>(() =>
    localMode ? { status: "loading" } : {
      status: "unavailable",
      message: "Local experiment records are disabled outside development."
    }
  );
  const [query, setQuery] = useState("");
  const [methodFilter, setMethodFilter] = useState(paperOnly ? "paper-simulate" : "all");
  const [selectedRun, setSelectedRun] = useState<RunRecord | null>(null);
  const [detailStatus, setDetailStatus] = useState<"idle" | "loading" | "error">("idle");

  const fetchRuns = useCallback(async (signal?: AbortSignal): Promise<RunListResponse> => {
    try {
      const result = await fetch("/api/experiments", { cache: "no-store", signal });
      if (!result.ok) return { status: "unavailable", message: "The local experiment store is not available." };
      return (await result.json()) as RunListResponse;
    } catch (error) {
      return {
        status: "unavailable",
        message: error instanceof Error && error.name === "AbortError"
          ? "The experiment request was cancelled."
          : "Could not reach the local experiment store."
      };
    }
  }, []);

  useEffect(() => {
    if (!localMode) return;
    const controller = new AbortController();
    void fetchRuns(controller.signal).then((payload) => {
      if (!controller.signal.aborted) setResponse(payload);
    });
    return () => controller.abort();
  }, [localMode, fetchRuns]);

  const runs = useMemo(() => (response.status === "available" ? response.runs : []), [response]);
  const filteredRuns = useMemo(() => {
    const term = query.trim().toLowerCase();
    return runs.filter((run) => {
      const matchesMethod = (methodFilter === "all" || run.command === methodFilter) &&
        (!paperOnly || run.command === "paper-simulate");
      const searchable = [run.experiment, run.instrument_id, run.dataset_file, run.run_id].join(" ").toLowerCase();
      return matchesMethod && (!term || searchable.includes(term));
    });
  }, [runs, query, methodFilter, paperOnly]);

  const refresh = () => {
    setResponse({ status: "loading" });
    void fetchRuns().then(setResponse);
  };

  const openRun = async (runId: string) => {
    setDetailStatus("loading");
    setSelectedRun(null);
    try {
      const result = await fetch("/api/experiments/" + encodeURIComponent(runId), { cache: "no-store" });
      if (!result.ok) throw new Error("Run detail unavailable");
      const payload = (await result.json()) as RunDetailResponse;
      if (payload.status !== "available") throw new Error(payload.message ?? "Run detail unavailable");
      setSelectedRun(payload.run);
      setDetailStatus("idle");
    } catch {
      setDetailStatus("error");
    }
  };

  const backtests = runs.filter((run) => run.command === "backtest").length;
  const modelRuns = runs.filter((run) => run.command === "train-lightgbm").length;
  const walkForwardRuns = runs.filter((run) => run.command === "walk-forward-lightgbm").length;
  const portfolioRuns = runs.filter((run) => run.command === "portfolio-backtest").length;
  const paperRuns = runs.filter((run) => run.command === "paper-simulate").length;

  const experimentColumns: DataTableColumn<RunSummary>[] = paperOnly
    ? [
        {
          id: "simulation",
          header: "Simulation",
          sortValue: (run) => run.experiment,
          cell: (run) => (
            <>
              <button
                type="button"
                className="experiment-run-link"
                onClick={() => void openRun(run.run_id)}
                aria-haspopup="dialog"
                aria-label={"Open saved paper simulation details for " + run.experiment}
              >
                {run.experiment}
              </button>
              <span className="experiment-run-id">{run.run_id}</span>
            </>
          )
        },
        {
          id: "assets",
          header: "Assets",
          sortValue: (run) => run.instrument_id,
          cell: (run) => <><strong>{run.instrument_id}</strong><span>{run.asset_class}</span></>
        },
        {
          id: "equity",
          header: "Ending equity",
          sortValue: (run) => typeof run.summary.ending_equity === "number" ? run.summary.ending_equity : null,
          cell: (run) => (
            <>
              <strong>
                {formatMetric("ending_equity", run.summary.ending_equity)}
                {run.base_currency ? " " + run.base_currency : ""}
              </strong>
              <span>{run.base_currency ? "Saved base currency" : "Base currency not recorded"}</span>
            </>
          )
        },
        {
          id: "positions",
          header: "Positions / reserves",
          sortValue: (run) => run.open_position_count ?? null,
          cell: (run) => (
            <>
              <strong>{run.open_position_count ?? "—"}</strong>
              <span>
                {run.reserved_cash_currency_count === undefined || run.reserved_cash_currency_count === null
                  ? "Reservation details unavailable"
                  : run.reserved_cash_currency_count === 0
                    ? "No reserved cash in final snapshot"
                    : run.reserved_cash_currency_count + " currencies with reserved cash"}
              </span>
            </>
          )
        },
        {
          id: "fills",
          header: "Simulated fills",
          sortValue: (run) => typeof run.summary.fill_count === "number" ? run.summary.fill_count : null,
          cell: (run) => <strong>{String(run.summary.fill_count ?? "—")}</strong>
        },
        {
          id: "created",
          header: "Created",
          sortValue: (run) => run.created_at,
          cell: (run) => <span className="experiment-date"><Clock3 size={12} />{formatDate(run.created_at)}</span>
        },
        {
          id: "record",
          header: "Record",
          cell: () => <StatusChip tone="success"><CheckCircle2 size={12} /> Saved</StatusChip>
        }
      ]
    : [
        {
          id: "experiment",
          header: "Experiment",
          sortValue: (run) => run.experiment,
          cell: (run) => (
            <>
              <button
                type="button"
                className="experiment-run-link"
                onClick={() => void openRun(run.run_id)}
                aria-haspopup="dialog"
                aria-label={"Open saved run details for " + run.experiment}
              >
                {run.experiment}
              </button>
              <span className="experiment-run-id">{run.run_id}</span>
            </>
          )
        },
        {
          id: "instrument",
          header: "Instrument",
          sortValue: (run) => run.instrument_id,
          cell: (run) => <><strong>{run.instrument_id}</strong><span>{run.asset_class}</span></>
        },
        {
          id: "dataset",
          header: "Dataset",
          sortValue: (run) => run.dataset_file,
          cell: (run) => <><strong>{run.dataset_file}</strong><span>{run.observation_count.toLocaleString()} observations</span></>
        },
        {
          id: "method",
          header: "Method",
          sortValue: (run) => commandLabels[run.command],
          cell: (run) => <StatusChip tone="neutral">{commandLabels[run.command]}</StatusChip>
        },
        {
          id: "metric",
          header: "Primary metric",
          sortValue: (run) => {
            const key = run.command === "backtest" || run.command === "paper-simulate" || run.command === "portfolio-backtest"
              ? "total_return"
              : "accuracy_at_0_5";
            return typeof run.summary[key] === "number" ? Number(run.summary[key]) : null;
          },
          cell: (run) => {
            const primary = primaryMetric(run);
            return <><strong>{primary.value}</strong><span>{primary.label}</span></>;
          }
        },
        {
          id: "created",
          header: "Created",
          sortValue: (run) => run.created_at,
          cell: (run) => <span className="experiment-date"><Clock3 size={12} />{formatDate(run.created_at)}</span>
        },
        {
          id: "record",
          header: "Status",
          cell: () => <StatusChip tone="success"><CheckCircle2 size={12} /> Saved</StatusChip>
        }
      ];


  if (!localMode) {
    return (
      <section className="experiment-workspace">
        <div className="experiment-workspace-heading">
          <div>
            <h2>{paperOnly ? "Local paper workspace" : "Experiment history"}</h2>
            <p>{paperOnly
              ? "Saved paper-ledger snapshots are local research records, not a connected brokerage or exchange account."
              : "Private research artefacts are not served by production deployments."}</p>
          </div>
          <StatusChip tone="neutral">Local development only</StatusChip>
        </div>
        <div className="experiment-empty">
          <ShieldAlert size={20} />
          <h3>Local run store disabled</h3>
          <p>Authenticated, role-aware access is required before experiment records can be exposed outside this machine.</p>
        </div>
      </section>
    );
  }

  return (
    <div className="experiment-workspace">
      <section className="experiment-history-panel">
        <div className="experiment-workspace-heading">
          <div>
            <div className="dataset-section-kicker">Research records</div>
            <h2>{paperOnly ? "Portfolio activity" : "Experiment history"}</h2>
            <p>{paperOnly
              ? "Review isolated historical simulations, multi-currency cash, open positions, reservations and the decisions behind each proposed order."
              : "Completed CLI runs saved with their dataset checksum, configuration and evaluation results."}</p>
          </div>
          <div className="experiment-history-actions">
            {response.status === "available" ? (
              <span className="inventory-generated">Updated {formatDate(response.generated_at)}</span>
            ) : null}
            <Button type="button" variant="outline" size="small" className="inventory-refresh" onClick={refresh} disabled={response.status === "loading"}>
              <RefreshCw size={14} aria-hidden="true" /> Refresh runs
            </Button>
          </div>
        </div>

        {response.status === "loading" ? (
          <div className="experiment-loading" role="status" aria-live="polite" aria-busy="true">
            <span className="sr-only">Loading saved experiment runs…</span>
            <div className="experiment-loading-grid">
              {[0, 1, 2, 3].map((item) => (
                <div className="experiment-loading-card" key={item}>
                  <Skeleton className="inventory-skeleton-label" />
                  <Skeleton className="inventory-skeleton-value" />
                  <Skeleton className="inventory-skeleton-caption" />
                </div>
              ))}
            </div>
            <Skeleton className="experiment-skeleton-table" />
          </div>
        ) : null}

        {response.status === "not_generated" ? (
          <div className="experiment-empty">
            <FlaskConical size={20} />
            <h3>No experiment records yet</h3>
            <p>{paperOnly
              ? "No paper simulation records exist yet. Run the local paper simulator from the repository root."
              : "Run a backtest, model evaluation or paper simulation from the repository root. Completed runs are saved automatically."}</p>
            <code>{paperOnly
              ? "atlas research paper-simulate --input datasets/your-data.csv --account-id paper-demo-001"
              : "atlas research backtest --input datasets/your-data.csv"}</code>
          </div>
        ) : null}

        {response.status === "unavailable" ? (
          <div className="inventory-error" role="alert">
            <AlertTriangle size={15} />{response.message ?? "The experiment store is unavailable."}
            <Button type="button" variant="outline" size="small" onClick={refresh}>Retry</Button>
          </div>
        ) : null}

        {response.status === "available" ? (
          <>
            <div className="experiment-summary-grid">
              {paperOnly ? (
                <>
                  <div><span>Paper runs</span><strong>{paperRuns}</strong><small>Saved local simulations</small></div>
                  <div><span>Accepted orders</span><strong>{runs.filter((run) => run.command === "paper-simulate").reduce((sum, run) => sum + Number(run.summary.accepted_orders ?? 0), 0)}</strong><small>Passed both gates</small></div>
                  <div><span>Rejected orders</span><strong>{runs.filter((run) => run.command === "paper-simulate").reduce((sum, run) => sum + Number(run.summary.rejected_orders ?? 0), 0)}</strong><small>Blocked by a gate</small></div>
                  <div><span>Simulated fills</span><strong>{runs.filter((run) => run.command === "paper-simulate").reduce((sum, run) => sum + Number(run.summary.fill_count ?? 0), 0)}</strong><small>No exchange orders sent</small></div>
                </>
              ) : (
                <>
                  <div><span>Total runs</span><strong>{response.run_count}</strong><small>Latest 100 at most</small></div>
                  <div><span>Backtests</span><strong>{backtests}</strong><small>Long-only historical tests</small></div>
                  <div><span>LightGBM training runs</span><strong>{modelRuns}</strong><small>Saved training-command runs</small></div>
                  <div><span>Walk-forward</span><strong>{walkForwardRuns}</strong><small>Chronological test folds</small></div>
                  <div><span>Portfolio runs</span><strong>{portfolioRuns}</strong><small>Multi-asset replay</small></div>
                </>
              )}
            </div>
            {response.truncated || response.invalid_artifacts > 0 ? (
              <div className="experiment-list-warning">
                <AlertTriangle size={14} />
                {response.truncated ? "Only the newest 100 run files are shown. " : ""}
                {response.invalid_artifacts > 0 ? response.invalid_artifacts + " invalid or oversized artefact(s) were skipped." : ""}
              </div>
            ) : null}
            <div className="experiment-toolbar">
              <label className="inventory-search">
                <Search size={15} />
                <Input
                  type="search"
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                  placeholder={paperOnly ? "Search simulations or instruments" : "Search runs, instruments or datasets"}
                  aria-label={paperOnly ? "Search paper simulations" : "Search experiments"}
                />
              </label>
              {!paperOnly ? (
                <label className="inventory-filter">
                  <span>Method</span>
                  <Select value={methodFilter} onChange={(event) => setMethodFilter(event.target.value)}>
                    <option value="all">All methods</option>
                    <option value="backtest">Backtest</option>
                    <option value="train-lightgbm">LightGBM test</option>
                    <option value="walk-forward-lightgbm">Walk-forward</option>
                    <option value="paper-simulate">Paper simulation</option>
                    <option value="portfolio-backtest">Portfolio backtest</option>
                  </Select>
                </label>
              ) : (
                <div className="paper-simulation-scope"><StatusChip tone="neutral">Paper simulations only</StatusChip></div>
              )}
            </div>
            <div className="experiment-results-meta" role="status" aria-live="polite">
              <span>Showing <strong>{filteredRuns.length}</strong> of <strong>{runs.length}</strong> saved runs</span>
              <span>{query || (!paperOnly && methodFilter !== "all")
                ? "Filters applied"
                : paperOnly ? "Saved paper simulations" : "Latest local records"}</span>
            </div>
            {filteredRuns.length === 0 ? (
              <div className="inventory-no-results experiment-no-results" role="status">
                <div className="inventory-no-results-copy">
                  <Search size={18} aria-hidden="true" />
                  <div>
                    <strong>{runs.length === 0 ? (paperOnly ? "No paper simulations saved" : "No saved runs yet") : "No matching runs"}</strong>
                    <span>{runs.length === 0
                      ? paperOnly
                        ? "Run the local paper simulator from the repository root to create a saved portfolio replay."
                        : "Run a research workflow from the repository root to create a local result."
                      : "Try another search term or clear the method filter."}</span>
                  </div>
                </div>
                {runs.length > 0 ? (
                  <Button type="button" variant="ghost" size="small" onClick={() => {
                    setQuery("");
                    setMethodFilter(paperOnly ? "paper-simulate" : "all");
                  }}>
                    Clear filters
                  </Button>
                ) : null}
              </div>
            ) : (
              <DataTable
                rows={filteredRuns}
                columns={experimentColumns}
                getRowId={(run) => run.run_id}
                rowClassName={(run) => selectedRun?.run_id === run.run_id ? "selected" : ""}
                tableClassName="experiment-table"
                wrapperClassName="experiment-table-wrap"
                ariaLabel={paperOnly ? "Paper portfolio simulations" : "Saved experiment runs"}
              />
            )}
          </>
        ) : null}
      </section>

      {detailStatus === "loading" ? <div className="inventory-state" role="status">Loading selected experiment artefact…</div> : null}
      {detailStatus === "error" ? (
        <div className="inventory-error" role="alert">
          <AlertTriangle size={15} />The selected experiment artefact could not be loaded.
          <button type="button" onClick={() => setDetailStatus("idle")}>Dismiss</button>
        </div>
      ) : null}
      {selectedRun ? (
        <ExperimentRunDialog run={selectedRun} onClose={() => setSelectedRun(null)} />
      ) : null}

      <div className="experiment-local-note">
        <ArrowDownRight size={14} />
        Run artefacts are stored under .atlas/runs and ignored by Git. This local endpoint is unavailable outside development mode.
      </div>
    </div>
  );
}
