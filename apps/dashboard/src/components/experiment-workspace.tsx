"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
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

type MetricMap = Record<string, number | string | null>;

type RunSummary = {
  run_id: string;
  created_at: string;
  command: "backtest" | "train-lightgbm" | "walk-forward-lightgbm";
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

type RunRecord = {
  schema_version: "atlas.experiment-run.v1";
  run_id: string;
  created_at: string;
  command: RunSummary["command"];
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

type RunDetailResponse =
  | { status: "available"; run: RunRecord }
  | { status: "unavailable" | "invalid_artifact"; message?: string };

const commandLabels: Record<RunSummary["command"], string> = {
  backtest: "Baseline backtest",
  "train-lightgbm": "LightGBM test",
  "walk-forward-lightgbm": "Walk-forward"
};

const metricLabels: Record<string, string> = {
  total_return: "Total return",
  annualized_return: "Annualised return",
  annualized_volatility: "Annualised volatility",
  zero_hurdle_sharpe: "Zero-hurdle Sharpe",
  max_drawdown: "Maximum drawdown",
  total_turnover: "Total turnover",
  average_exposure: "Average exposure",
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
  out_of_sample_samples: "Out-of-sample samples"
};

const percentageMetrics = new Set([
  "total_return",
  "annualized_return",
  "annualized_volatility",
  "max_drawdown",
  "average_exposure",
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
  if (key === "periods" || key === "fold_count" || key === "out_of_sample_samples") {
    return value.toLocaleString();
  }
  return value.toFixed(3);
}

function metricLabel(key: string): string {
  return metricLabels[key] ?? key.replaceAll("_", " ").replace(/^./, (letter) => letter.toUpperCase());
}

function primaryMetric(run: RunSummary): { label: string; value: string } {
  const key = run.command === "backtest"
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

function RunDetail({ run }: { run: RunRecord }) {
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

      <ConfigurationList config={run.config} />
      <div className="experiment-boundary">
        <Activity size={14} />
        Historical research artefact only. It is not a live signal, investment recommendation, Shariah ruling or transaction instruction.
      </div>
    </section>
  );
}

export function ExperimentWorkspace({ localMode }: { localMode: boolean }) {
  const [response, setResponse] = useState<RunListResponse | { status: "loading" }>(() =>
    localMode ? { status: "loading" } : {
      status: "unavailable",
      message: "Local experiment records are disabled outside development."
    }
  );
  const [query, setQuery] = useState("");
  const [methodFilter, setMethodFilter] = useState("all");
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

  const runs = response.status === "available" ? response.runs : [];
  const filteredRuns = useMemo(() => {
    const term = query.trim().toLowerCase();
    return runs.filter((run) => {
      const matchesMethod = methodFilter === "all" || run.command === methodFilter;
      const searchable = [run.experiment, run.instrument_id, run.dataset_file, run.run_id].join(" ").toLowerCase();
      return matchesMethod && (!term || searchable.includes(term));
    });
  }, [runs, query, methodFilter]);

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

  if (!localMode) {
    return (
      <section className="experiment-workspace">
        <div className="experiment-workspace-heading">
          <div>
            <h2>Experiment history</h2>
            <p>Private research artefacts are not served by production deployments.</p>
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
            <h2>Experiment history</h2>
            <p>Completed CLI runs saved with their dataset checksum, configuration and evaluation results.</p>
          </div>
          <div className="experiment-history-actions">
            {response.status === "available" ? (
              <span className="inventory-generated">Updated {formatDate(response.generated_at)}</span>
            ) : null}
            <button type="button" className="inventory-refresh" onClick={refresh} disabled={response.status === "loading"}>
              <RefreshCw size={14} /> Refresh
            </button>
          </div>
        </div>

        {response.status === "loading" ? <div className="inventory-state" role="status">Loading saved experiment runs…</div> : null}

        {response.status === "not_generated" ? (
          <div className="experiment-empty">
            <FlaskConical size={20} />
            <h3>No experiment records yet</h3>
            <p>Run a backtest or model evaluation from the repository root. Completed runs are saved automatically.</p>
            <code>atlas research backtest --input datasets/your-data.csv</code>
          </div>
        ) : null}

        {response.status === "unavailable" ? (
          <div className="inventory-error" role="alert">
            <AlertTriangle size={15} />{response.message ?? "The experiment store is unavailable."}
            <button type="button" onClick={refresh}>Retry</button>
          </div>
        ) : null}

        {response.status === "available" ? (
          <>
            <div className="experiment-summary-grid">
              <div><span>Total runs</span><strong>{response.run_count}</strong><small>Latest 100 at most</small></div>
              <div><span>Backtests</span><strong>{backtests}</strong><small>Long-only historical tests</small></div>
              <div><span>Model tests</span><strong>{modelRuns}</strong><small>Held-out evaluation</small></div>
              <div><span>Walk-forward</span><strong>{walkForwardRuns}</strong><small>Chronological test folds</small></div>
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
                <input
                  type="search"
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                  placeholder="Search runs, instruments or datasets"
                  aria-label="Search experiments"
                />
              </label>
              <label className="inventory-filter">
                <span>Method</span>
                <select value={methodFilter} onChange={(event) => setMethodFilter(event.target.value)}>
                  <option value="all">All methods</option>
                  <option value="backtest">Backtest</option>
                  <option value="train-lightgbm">LightGBM test</option>
                  <option value="walk-forward-lightgbm">Walk-forward</option>
                </select>
              </label>
            </div>
            {filteredRuns.length === 0 ? (
              <div className="inventory-no-results">No runs match the current search and filter.</div>
            ) : (
              <div className="experiment-table-wrap">
                <table className="experiment-table">
                  <thead>
                    <tr><th>Experiment</th><th>Instrument</th><th>Dataset</th><th>Method</th><th>Primary metric</th><th>Created</th><th>Status</th></tr>
                  </thead>
                  <tbody>
                    {filteredRuns.map((run) => {
                      const primary = primaryMetric(run);
                      return (
                        <tr key={run.run_id} className={selectedRun?.run_id === run.run_id ? "selected" : ""}>
                          <td>
                            <button type="button" className="experiment-run-link" onClick={() => void openRun(run.run_id)}>
                              {run.experiment}
                            </button>
                            <span className="experiment-run-id">{run.run_id}</span>
                          </td>
                          <td><strong>{run.instrument_id}</strong><span>{run.asset_class}</span></td>
                          <td><strong>{run.dataset_file}</strong><span>{run.observation_count.toLocaleString()} observations</span></td>
                          <td><StatusChip tone="neutral">{commandLabels[run.command]}</StatusChip></td>
                          <td><strong>{primary.value}</strong><span>{primary.label}</span></td>
                          <td><span className="experiment-date"><Clock3 size={12} />{formatDate(run.created_at)}</span></td>
                          <td><StatusChip tone="success"><CheckCircle2 size={12} /> Saved</StatusChip></td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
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
        <div className="experiment-selected-run">
          <button type="button" className="experiment-dismiss" onClick={() => setSelectedRun(null)} aria-label="Close run details">
            <X size={16} />
          </button>
          <RunDetail run={selectedRun} />
        </div>
      ) : null}

      <div className="experiment-local-note">
        <ArrowDownRight size={14} />
        Run artefacts are stored under .atlas/runs and ignored by Git. This local endpoint is unavailable outside development mode.
      </div>
    </div>
  );
}
