import { ArrowRight, Database, FileCheck2, ShieldAlert } from "lucide-react";
import { EmptyState, PageHeader, Panel, StatusChip } from "@/components/atlas-ui";

const sources = [
  {
    name: "Canonical CSV",
    type: "Local dataset adapter",
    description: "Read and write Atlas's canonical OHLC CSV contract. Validates timezone-aware timestamps, price ranges, volume semantics and duplicate observations.",
    command: "atlas data validate --input datasets/your-data.csv",
    status: "Implemented",
    tone: "success" as const
  },
  {
    name: "Binance public spot",
    type: "Read-only public market data",
    description: "Fetches public spot klines only. The adapter does not use account, order, margin, futures or withdrawal endpoints.",
    command: "atlas data fetch-binance --symbol BTCUSDT --quote USDT --interval 1d --limit 100 --output datasets/raw/btc.csv",
    status: "Implemented",
    tone: "success" as const
  },
  {
    name: "Alpha Vantage",
    type: "Daily equity and FX data",
    description: "Daily equity and FX adapters. Requires an API key. Equity daily OHLCV is currently raw and unadjusted; it is not suitable for return analysis across corporate actions without further treatment.",
    command: "ALPHAVANTAGE_API_KEY=… atlas data fetch-av-equity --symbol XYZ --currency USD --output datasets/raw/xyz.csv",
    status: "Credentials required",
    tone: "warning" as const
  }
];

export default function DatasetsPage() {
  return (
    <>
      <PageHeader
        eyebrow="Workspace / Data"
        title="Datasets"
        description="Review Atlas's market-data adapters, integrity checks and provenance requirements."
        action={<StatusChip tone="neutral">No live feed connected</StatusChip>}
      />

      <div className="callout" style={{ marginBottom: 18 }}>
        <ShieldAlert size={16} />
        Provider access is not the same as permission to redistribute or commercially use market data. Dataset rights remain unverified until reviewed.
      </div>

      <Panel title="Data source adapters" subtitle="Implemented in the Python package · not connected to this dashboard yet">
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Source</th>
                <th>Purpose</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {sources.map((source) => (
                <tr key={source.name}>
                  <td>
                    <div className="table-primary">{source.name}</div>
                    <div className="table-secondary">{source.type}</div>
                  </td>
                  <td>{source.description}</td>
                  <td><StatusChip tone={source.tone}>{source.status}</StatusChip></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>

      <div className="section-grid" style={{ marginTop: 16 }}>
        <section className="info-card">
          <div className="info-card-head">
            <div className="info-card-title">Provenance and integrity</div>
            <FileCheck2 size={16} color="#2b8176" />
          </div>
          <p className="info-card-copy">
            Provider downloads produce a JSON sidecar containing the CSV checksum, instrument identity, time range, non-secret request parameters, retrieval time and adjustment metadata.
          </p>
          <code className="info-card-code">atlas data verify-manifest --input datasets/your-data.csv</code>
        </section>
        <section className="info-card">
          <div className="info-card-head">
            <div className="info-card-title">Corporate-action treatment</div>
            <Database size={16} color="#6e8799" />
          </div>
          <p className="info-card-copy">
            The current equity daily adapter uses unadjusted OHLCV. Split and dividend treatment is not yet implemented as a normalized, independently validated data workflow.
          </p>
          <StatusChip tone="warning">Adjustment review required</StatusChip>
        </section>
      </div>

      <div style={{ marginTop: 16 }}>
        <Panel title="Imported datasets" subtitle="The dashboard does not yet persist or enumerate local CLI imports">
          <EmptyState
            icon={Database}
            title="No datasets registered in this workspace"
            description="Import and validate a CSV through the Atlas CLI. Read-only API connections will be surfaced here after the dashboard backend and authentication layer are integrated."
          />
        </Panel>
      </div>

      <footer className="page-footer">
        <span><strong>Data governance</strong> · Source metadata is not a trading approval.</span>
        <a className="text-link" href="https://github.com/mohammerd/atlas-quant" target="_blank" rel="noreferrer">
          Repository <ArrowRight size={12} />
        </a>
      </footer>
    </>
  );
}
