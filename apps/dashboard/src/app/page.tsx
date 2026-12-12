import {
  ArrowRight,
  CheckCircle2,
  Database,
  FileCheck2,
  FlaskConical,
  GitBranch,
  LockKeyhole,
  ShieldAlert
} from "lucide-react";
import Link from "next/link";
import { EmptyState, PageHeader, Panel, StatusChip } from "@/components/atlas-ui";

const workspaceStatus = [
  {
    label: "Dataset inventory",
    value: "Not connected",
    description: "Local CLI datasets are not yet listed in this interface.",
    icon: Database
  },
  {
    label: "Experiment history",
    value: "Not persisted",
    description: "Run metadata and result artefacts are not yet stored here.",
    icon: FlaskConical
  },
  {
    label: "Provenance checks",
    value: "CLI available",
    description: "SHA-256 manifests can be verified in the Python package.",
    icon: FileCheck2
  },
  {
    label: "Transaction access",
    value: "Disabled",
    description: "No broker, order endpoint or fund movement capability.",
    icon: LockKeyhole
  }
];

const workflowSteps = [
  {
    number: "01",
    title: "Prepare a dataset",
    description: "Import canonical OHLC data and validate timestamps, price ranges, duplicates and volume semantics.",
    status: "Python CLI available",
    href: "/datasets",
    action: "Review data requirements"
  },
  {
    number: "02",
    title: "Verify data provenance",
    description: "Check the dataset checksum, source metadata, retrieval details and corporate-action coverage.",
    status: "Python CLI available",
    href: "/datasets",
    action: "Review provenance controls"
  },
  {
    number: "03",
    title: "Run historical research",
    description: "Use the baseline backtester, LightGBM experiment or expanding walk-forward evaluation.",
    status: "Python CLI available",
    href: "/experiments",
    action: "Explore research methods"
  },
  {
    number: "04",
    title: "Review governance evidence",
    description: "Keep instrument-specific approval separate from software checks and require qualified review.",
    status: "Adviser review required",
    href: "/compliance",
    action: "Review policy boundaries"
  }
];

const dataSources = [
  {
    mark: "CSV",
    name: "Canonical CSV",
    description: "Local OHLC import and schema validation.",
    status: "CLI only",
    tone: "neutral" as const
  },
  {
    mark: "BN",
    name: "Binance public spot",
    description: "Public spot candles only; no account or order endpoints.",
    status: "CLI only",
    tone: "neutral" as const
  },
  {
    mark: "AV",
    name: "Alpha Vantage",
    description: "Daily equity and FX data; provider credentials required.",
    status: "Credentials required",
    tone: "warning" as const
  }
];

export default function OverviewPage() {
  return (
    <>
      <PageHeader
        eyebrow="Workspace / Overview"
        title="Research overview"
        description="A controlled workspace for preparing market data, evaluating quantitative methods and reviewing governance evidence."
        action={<StatusChip tone="neutral">Local preview</StatusChip>}
      />

      <section className="notice-banner" aria-label="Research environment boundary">
        <div className="notice-main">
          <div className="notice-icon"><ShieldAlert size={18} /></div>
          <div>
            <div className="notice-title">Research-only environment</div>
            <div className="notice-copy">
              This dashboard is not connected to live market data, a broker or an order execution service.
            </div>
          </div>
        </div>
        <div className="notice-side">
          <StatusChip tone="neutral"><LockKeyhole size={12} /> Execution disabled</StatusChip>
          <StatusChip tone="warning">Qualified review required</StatusChip>
        </div>
      </section>

      <section className="overview-status-grid" aria-label="Workspace integration status">
        {workspaceStatus.map((item) => {
          const Icon = item.icon;
          return (
            <article className="overview-status-card" key={item.label}>
              <div className="overview-status-topline">
                <span>{item.label}</span>
                <Icon size={17} strokeWidth={1.8} aria-hidden="true" />
              </div>
              <div className="overview-status-value">{item.value}</div>
              <p className="overview-status-copy">{item.description}</p>
            </article>
          );
        })}
      </section>

      <div className="overview-main-grid">
        <Panel
          title="Research workflow"
          subtitle="The intended sequence from raw data to independently reviewed research."
        >
          <ol className="workflow-list">
            {workflowSteps.map((step) => (
              <li className="workflow-step" key={step.number}>
                <span className="workflow-index">{step.number}</span>
                <div className="workflow-content">
                  <div className="workflow-heading">
                    <h3 className="workflow-title">{step.title}</h3>
                    <span className="workflow-status">{step.status}</span>
                  </div>
                  <p className="workflow-description">{step.description}</p>
                  <Link href={step.href} className="workflow-action">
                    {step.action}
                    <ArrowRight size={14} />
                  </Link>
                </div>
              </li>
            ))}
          </ol>
        </Panel>

        <div className="stack">
          <Panel
            title="Data source adapters"
            subtitle="Available in the Python package, not connected to this dashboard."
            action={<Link className="text-link" href="/datasets">Data details <ArrowRight size={13} /></Link>}
          >
            <div className="source-list">
              {dataSources.map((source) => (
                <div className="source-row" key={source.name}>
                  <div className="source-main">
                    <span className="source-mark">{source.mark}</span>
                    <div className="source-content">
                      <div className="source-name">{source.name}</div>
                      <p className="source-description">{source.description}</p>
                    </div>
                  </div>
                  <StatusChip tone={source.tone}>{source.status}</StatusChip>
                </div>
              ))}
            </div>
          </Panel>

          <Panel title="Research guardrails" subtitle="Current software policy posture">
            <div className="guardrail-list">
              <div className="guardrail-row">
                <span className="guardrail-icon"><LockKeyhole size={15} /></span>
                <div>
                  <div className="guardrail-title">No transaction execution</div>
                  <p className="guardrail-description">No broker credentials, order APIs or funds movement.</p>
                </div>
                <CheckCircle2 className="guardrail-state" size={16} />
              </div>
              <div className="guardrail-row">
                <span className="guardrail-icon"><FileCheck2 size={15} /></span>
                <div>
                  <div className="guardrail-title">Instrument review remains separate</div>
                  <p className="guardrail-description">Software checks do not issue a religious ruling.</p>
                </div>
                <ShieldAlert className="guardrail-state pending" size={16} />
              </div>
              <div className="guardrail-row">
                <span className="guardrail-icon"><Database size={15} /></span>
                <div>
                  <div className="guardrail-title">Data rights require verification</div>
                  <p className="guardrail-description">Provider access does not establish redistribution rights.</p>
                </div>
                <ShieldAlert className="guardrail-state pending" size={16} />
              </div>
            </div>
            <Link href="/compliance" className="text-link">View governance controls <ArrowRight size={13} /></Link>
          </Panel>
        </div>
      </div>

      <div className="overview-lower-grid">
        <Panel
          title="Research activity"
          subtitle="The dashboard does not yet persist experiment runs or display result artefacts."
          action={<Link className="text-link" href="/experiments">Research methods <ArrowRight size={13} /></Link>}
        >
          <EmptyState
            icon={FlaskConical}
            title="No experiment history connected"
            description="Run history, performance charts and diagnostic tables will appear here after the authenticated read-only research API is implemented."
            link={{ href: "/experiments", label: "Review available methods" }}
          />
        </Panel>

        <Panel title="Integrity controls" subtitle="Implemented in the Python research package">
          <div className="integrity-list">
            <div className="integrity-row">
              <span className="integrity-icon"><CheckCircle2 size={15} /></span>
              <div>
                <div className="integrity-title">CSV schema validation</div>
                <p className="integrity-description">Timestamp, duplicate, price-range and OHLC checks.</p>
              </div>
              <StatusChip tone="neutral">CLI available</StatusChip>
            </div>
            <div className="integrity-row">
              <span className="integrity-icon"><GitBranch size={15} /></span>
              <div>
                <div className="integrity-title">Dataset provenance manifests</div>
                <p className="integrity-description">SHA-256 checksum and retrieval metadata.</p>
              </div>
              <StatusChip tone="neutral">CLI available</StatusChip>
            </div>
            <div className="integrity-row">
              <span className="integrity-icon"><FileCheck2 size={15} /></span>
              <div>
                <div className="integrity-title">Corporate-action coverage</div>
                <p className="integrity-description">Adjustment quality must be assessed independently.</p>
              </div>
              <StatusChip tone="warning">Review required</StatusChip>
            </div>
          </div>
        </Panel>
      </div>

      <footer className="page-footer">
        <span><strong>Atlas Quant</strong> · Quantitative research workspace</span>
        <span>Illustrative interface only · No live feed or execution service</span>
      </footer>
    </>
  );
}
