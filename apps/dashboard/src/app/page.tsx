import {
  Activity,
  ArrowRight,
  ArrowUpRight,
  CheckCircle2,
  Database,
  FileCheck2,
  FlaskConical,
  LockKeyhole,
  Wallet
} from "lucide-react";
import Link from "next/link";
import { EmptyState, PageHeader, Panel, StatusChip } from "@/components/atlas-ui";

const workflow = [
  { number: "01", title: "Prepare the dataset", detail: "Import canonical OHLC data from a local file or supported public market-data adapter.", status: "CLI available", href: "/datasets", action: "Open data workspace" },
  { number: "02", title: "Validate and verify", detail: "Check schema, timestamps, checksums, source metadata, data rights and corporate-action coverage.", status: "CLI available", href: "/datasets", action: "Review data controls" },
  { number: "03", title: "Evaluate the method", detail: "Run historical baselines, portfolio comparisons, predictive experiments and walk-forward tests.", status: "CLI available", href: "/experiments", action: "Explore experiments" },
  { number: "04", title: "Review the paper result", detail: "Inspect the risk decision, instrument evidence, simulated fills and ledger history for a single-instrument replay.", status: "Paper only", href: "/paper", action: "Open paper portfolio" }
];

const markets = [
  { symbol: "EQ", name: "US equities", note: "Daily common-stock research; paper replay requires the full readiness bundle.", status: "Evidence required", tone: "warning" as const },
  { symbol: "SP", name: "Crypto spot", note: "Cash-funded spot research and long-only paper simulation; no curated token list.", status: "Spot only", tone: "neutral" as const },
  { symbol: "FX", name: "Foreign exchange", note: "Reference-rate data only. Currency settlement and multi-currency balances are not implemented.", status: "Disabled", tone: "warning" as const },
  { symbol: "DX", name: "Derivatives and short selling", note: "Margin, leverage, short positions, futures, options, perpetuals and CFDs are out of scope.", status: "Not supported", tone: "neutral" as const }
];

const dataSources = [
  { mark: "CSV", name: "Canonical CSV", detail: "Local import and schema validation", state: "CLI available" },
  { mark: "PQ", name: "Atlas Parquet + DuckDB", detail: "Exact-decimal snapshots and local profiling", state: "CLI available" },
  { mark: "BN", name: "Binance public spot", detail: "Public spot candles only", state: "CLI available" },
  { mark: "CC", name: "CCXT public spot", detail: "Optional native spot OHLCV adapter", state: "Optional" },
  { mark: "AV", name: "Alpha Vantage", detail: "Daily equity and FX reference data", state: "API key required" }
];

const operatingRules = [
  ["Cash-funded", "No borrowing, margin or leverage."],
  ["Long-only", "Sell orders cannot exceed recorded holdings."],
  ["Spot-only", "No futures, options, perpetuals, CFDs or short selling."],
  ["Evidence-led", "Missing, stale or mismatched inputs fail closed."]
];

// These are source-code inventory counts, not live service-health indicators.
const metrics = [
  {
    label: "Data input types and providers",
    value: String(dataSources.length).padStart(2, "0"),
    detail: "Implemented interfaces; connectivity and data rights are not checked here",
    icon: Database
  },
  {
    label: "Research workflow steps",
    value: String(workflow.length).padStart(2, "0"),
    detail: "Documented local workflow stages, not completed user runs",
    icon: FlaskConical
  },
  {
    label: "Live market feeds",
    value: "None",
    detail: "No streaming live price feed is connected to this dashboard",
    icon: Activity
  },
  {
    label: "Broker connections",
    value: "None",
    detail: "No broker account, live order or funds-transfer connection exists",
    icon: LockKeyhole
  }
];

export default function OverviewPage() {
  return (
    <>
      <PageHeader
        eyebrow="Atlas / Research desk"
        title="Research overview"
        description="A focused workspace for market data, quantitative experiments and controlled paper portfolios."
        action={<StatusChip tone="neutral">Local research preview</StatusChip>}
      />

      <section className="overview-hero" aria-labelledby="overview-hero-title">
        <div className="overview-hero-copy">
          <p className="overview-hero-eyebrow">ATLAS QUANT · RESEARCH ENVIRONMENT</p>
          <h2 id="overview-hero-title">Build conviction from evidence.</h2>
          <p className="overview-hero-description">
            Bring data integrity, repeatable experiments and risk-aware paper portfolios into one
            disciplined research workflow. No live execution. No borrowed capital.
          </p>
          <div className="overview-hero-actions">
            <Link href="/experiments" className="button-primary">Open experiments <ArrowUpRight size={15} /></Link>
            <Link href="/datasets" className="hero-secondary-link">Prepare a dataset <ArrowRight size={14} /></Link>
          </div>
          <div className="overview-hero-principles" aria-label="Operating principles">
            <span><CheckCircle2 size={14} /> Cash-funded</span>
            <span><CheckCircle2 size={14} /> Long-only by default</span>
            <span><LockKeyhole size={14} /> Execution locked</span>
          </div>
        </div>

        <aside className="overview-environment" aria-label="Current environment state">
          <div className="overview-environment-heading">
            <div>
              <span className="overview-environment-kicker">ENVIRONMENT STATUS</span>
              <strong>Local research instance</strong>
            </div>
            <StatusChip tone="neutral">Preview</StatusChip>
          </div>
          <div className="overview-environment-row"><span>Market data</span><strong>Read-only adapters</strong></div>
          <div className="overview-environment-row"><span>Research engine</span><strong>Python CLI</strong></div>
          <div className="overview-environment-row"><span>Paper ledger</span><strong>Local SQLite</strong></div>
          <div className="overview-environment-row">
            <span>Live execution</span>
            <strong className="environment-disabled"><LockKeyhole size={13} /> Disabled</strong>
          </div>
          <p className="overview-environment-note">
            Dashboard data routes are development-only and are not exposed as a production service.
          </p>
        </aside>
      </section>

      <p className="muted-text" role="note">
        Capability inventory only: these values are derived from the declared workflow and adapter lists.
        They do not report live connectivity, provider health, data rights, or actual research performance.
      </p>
      <section className="overview-metrics-grid" aria-label="Workspace capabilities">
        {metrics.map((metric) => {
          const Icon = metric.icon;
          return (
            <article className="overview-metric" key={metric.label}>
              <div className="overview-metric-top"><span>{metric.label}</span><Icon size={17} aria-hidden="true" /></div>
              <div className="overview-metric-value">{metric.value}</div>
              <p>{metric.detail}</p>
            </article>
          );
        })}
      </section>

      <div className="overview-content-grid">
        <div className="overview-main-column">
          <Panel title="Research lifecycle" subtitle="Follow the same sequence from raw market data to an inspected paper result.">
            <ol className="workflow-list">
              {workflow.map((step) => (
                <li className="workflow-step" key={step.number}>
                  <span className="workflow-index">{step.number}</span>
                  <div className="workflow-content">
                    <div className="workflow-heading">
                      <h3 className="workflow-title">{step.title}</h3>
                      <span className="workflow-status">{step.status}</span>
                    </div>
                    <p className="workflow-description">{step.detail}</p>
                    <Link href={step.href} className="workflow-action">{step.action} <ArrowRight size={14} /></Link>
                  </div>
                </li>
              ))}
            </ol>
          </Panel>

          <Panel title="Data connections" subtitle="These interfaces are available in the Python package; the dashboard itself does not fetch prices.">
            <div className="source-list">
              {dataSources.map((source) => (
                <div className="source-row" key={source.name}>
                  <div className="source-main">
                    <span className="source-mark">{source.mark}</span>
                    <div className="source-content">
                      <div className="source-name">{source.name}</div>
                      <p className="source-description">{source.detail}</p>
                    </div>
                  </div>
                  <StatusChip tone="neutral">{source.state}</StatusChip>
                </div>
              ))}
            </div>
          </Panel>
        </div>

        <div className="overview-aside-column">
          <Panel title="Market coverage" subtitle="Current data and paper-simulation boundaries.">
            <div className="market-coverage-list">
              {markets.map((market) => (
                <div className="market-coverage-row" key={market.name}>
                  <span className="market-coverage-mark">{market.symbol}</span>
                  <div className="market-coverage-copy">
                    <div className="market-coverage-heading">
                      <strong>{market.name}</strong>
                      <StatusChip tone={market.tone}>{market.status}</StatusChip>
                    </div>
                    <p>{market.note}</p>
                  </div>
                </div>
              ))}
            </div>
          </Panel>

          <Panel title="Operating rules" subtitle="Controls applied to the paper-research scope.">
            <div className="operating-rule-list">
              {operatingRules.map(([title, detail]) => (
                <div className="operating-rule-row" key={title}>
                  <span className="operating-rule-icon"><CheckCircle2 size={15} /></span>
                  <div><strong>{title}</strong><p>{detail}</p></div>
                </div>
              ))}
            </div>
          </Panel>
        </div>
      </div>

      <div className="overview-release-grid">
        <Panel title="Next release gate" subtitle="Evidence still required before the project can move beyond a local research demo.">
          <div className="release-gate-heading">
            <div>
              <strong>Operational evidence pending</strong>
              <p>Passing automated tests is necessary, but it is not a substitute for real data and supervised observation.</p>
            </div>
            <StatusChip tone="warning">Not production-ready</StatusChip>
          </div>
          <ul className="release-gate-list">
            <li><FileCheck2 size={15} /> Licensed, appropriately adjusted historical equity data.</li>
            <li><FileCheck2 size={15} /> Independently verified instrument and provider evidence.</li>
            <li><FileCheck2 size={15} /> A supervised observation record using entitled data.</li>
            <li><LockKeyhole size={15} /> Authentication, access control and backups before remote deployment.</li>
          </ul>
          <Link href="/audit" className="text-link">Review audit and observation boundaries <ArrowRight size={13} /></Link>
        </Panel>

        <Panel title="Paper portfolio" subtitle="Open the local paper workspace to inspect saved historical simulations.">
          <EmptyState
            icon={Wallet}
            title="Review saved paper simulations"
            description="The paper workspace shows saved local run artefacts when they exist. No live account balances or broker activity are connected."
            link={{ href: "/paper", label: "Open paper workspace" }}
          />
        </Panel>
      </div>

      <footer className="page-footer">
        <span><strong>Atlas Quant</strong> · Research-first, paper-only workspace</span>
        <span>No live prices · No broker connection · No order execution</span>
      </footer>
    </>
  );
}
