import {
  Activity,
  ArrowRight,
  CalendarClock,
  CheckCircle2,
  Database,
  FileCheck2,
  FlaskConical,
  GitBranch,
  ShieldAlert
} from "lucide-react";
import Link from "next/link";
import { DashboardChart } from "@/components/dashboard-chart";
import { EmptyState, MetricCard, PageHeader, Panel, StatusChip } from "@/components/atlas-ui";

const connectors = [
  {
    name: "Local CSV",
    detail: "Canonical OHLC import and validation",
    mark: "CSV",
    status: "Implemented",
    tone: "success" as const
  },
  {
    name: "Binance public spot",
    detail: "Read-only public spot candles",
    mark: "BN",
    status: "Implemented",
    tone: "success" as const
  },
  {
    name: "Alpha Vantage",
    detail: "Daily equity and FX · API key required",
    mark: "AV",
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
        description="A single view of Atlas data readiness, quantitative research and governance controls."
        action={<StatusChip tone="neutral">Private research instance</StatusChip>}
      />

      <div className="notice-banner">
        <div className="notice-main">
          <div className="notice-icon"><ShieldAlert size={17} /></div>
          <div>
            <div className="notice-title">Research-only environment</div>
            <div className="notice-copy">
              No broker is connected. This workspace cannot place orders or move funds.
            </div>
          </div>
        </div>
        <div className="notice-side">
          <StatusChip tone="success"><CheckCircle2 size={11} /> Order routing disabled</StatusChip>
          <StatusChip tone="warning">Shariah review required</StatusChip>
        </div>
      </div>

      <div className="metrics-grid">
        <MetricCard
          label="Data adapters"
          value="03"
          caption="CSV · Binance · Alpha Vantage"
          icon={Database}
          accent
        />
        <MetricCard
          label="Research workflows"
          value="03"
          caption="Backtest · LightGBM · Walk-forward"
          icon={FlaskConical}
        />
        <MetricCard
          label="Transaction access"
          value="Disabled"
          caption="No broker or order execution layer"
          icon={ShieldAlert}
        />
        <MetricCard
          label="Shariah governance"
          value="Review required"
          caption="Draft charter; adviser review pending"
          icon={FileCheck2}
        />
      </div>

      <div className="overview-grid">
        <DashboardChart />

        <div className="stack">
          <Panel
            title="Data connections"
            subtitle="Adapter availability · not live connection status"
            action={<Link className="text-link" href="/datasets">View all <ArrowRight size={12} /></Link>}
          >
            <div className="connector-list">
              {connectors.map((connector) => (
                <div className="connector-row" key={connector.name}>
                  <div className="connector-main">
                    <div className="connector-mark">{connector.mark}</div>
                    <div>
                      <div className="connector-name">{connector.name}</div>
                      <div className="connector-caption">{connector.detail}</div>
                    </div>
                  </div>
                  <StatusChip tone={connector.tone}>{connector.status}</StatusChip>
                </div>
              ))}
            </div>
          </Panel>

          <Panel title="Governance controls" subtitle="Current default policy posture">
            <div className="governance-list">
              <div className="governance-item">
                <div className="governance-icon"><ShieldAlert size={14} /></div>
                <div>
                  <div className="governance-label">Execution gate</div>
                  <div className="governance-description">No broker, order API or live execution path.</div>
                </div>
                <StatusChip tone="success">Disabled</StatusChip>
              </div>
              <div className="governance-item">
                <div className="governance-icon"><FileCheck2 size={14} /></div>
                <div>
                  <div className="governance-label">Instrument review</div>
                  <div className="governance-description">Current, instrument-specific qualified review required.</div>
                </div>
              </div>
              <div className="governance-item">
                <div className="governance-icon"><Database size={14} /></div>
                <div>
                  <div className="governance-label">Data rights</div>
                  <div className="governance-description">Dataset manifests default to unverified rights.</div>
                </div>
              </div>
            </div>
            <Link href="/compliance" className="text-link">Review policy posture <ArrowRight size={12} /></Link>
          </Panel>
        </div>
      </div>

      <div className="bottom-grid">
        <Panel
          title="Research activity"
          subtitle="Runs are not yet stored or displayed in the dashboard"
          action={<Link className="text-link" href="/experiments">Research methods <ArrowRight size={12} /></Link>}
        >
          <EmptyState
            icon={Activity}
            title="No experiment runs recorded"
            description="The Python CLI supports the baseline backtester, LightGBM classification and expanding-window walk-forward evaluation. Dashboard run history is a later integration."
            link={{ href: "/experiments", label: "Explore research workflows" }}
          />
        </Panel>
        <Panel title="Data integrity" subtitle="Dataset controls available in the Python research package">
          <div className="governance-list">
            <div className="governance-item">
              <div className="governance-icon"><CheckCircle2 size={14} /></div>
              <div>
                <div className="governance-label">CSV validation</div>
                <div className="governance-description">Timestamp, duplicate and OHLC checks.</div>
              </div>
              <StatusChip tone="success">Available</StatusChip>
            </div>
            <div className="governance-item">
              <div className="governance-icon"><GitBranch size={14} /></div>
              <div>
                <div className="governance-label">Provenance manifests</div>
                <div className="governance-description">SHA-256 checksum and dataset metadata.</div>
              </div>
              <StatusChip tone="success">Available</StatusChip>
            </div>
            <div className="governance-item">
              <div className="governance-icon"><CalendarClock size={14} /></div>
              <div>
                <div className="governance-label">Corporate actions</div>
                <div className="governance-description">Adjustment coverage must be assessed separately.</div>
              </div>
              <StatusChip tone="warning">Not assessed</StatusChip>
            </div>
          </div>
        </Panel>
      </div>

      <footer className="page-footer">
        <span><strong>Atlas Quant</strong> · Research interface preview</span>
        <span>Illustrative chart data only · No live feed</span>
      </footer>
    </>
  );
}
