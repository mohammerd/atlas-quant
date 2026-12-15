import { ArrowRight, Database, FileCheck2, ShieldAlert } from "lucide-react";
import { DatasetInventory } from "@/components/dataset-inventory";
import { PageHeader, Panel, StatusChip } from "@/components/atlas-ui";

const sources = [
  {
    name: "Canonical CSV",
    type: "Local dataset adapter",
    description: "Reads the canonical OHLC contract and checks timezone-aware timestamps, price ranges, duplicate observations and volume semantics.",
    command: "atlas data validate --input datasets/your-data.csv",
    status: "CLI available",
    tone: "neutral" as const
  },
  {
    name: "Atlas Parquet",
    type: "Local analytical dataset format",
    description: "Versioned PyArrow snapshots preserve exact decimal OHLCV values and UTC timestamps; DuckDB can profile coverage locally.",
    command: "atlas data validate-parquet --input datasets/processed/your-data.parquet",
    status: "CLI available",
    tone: "neutral" as const
  },
  {
    name: "Binance public spot",
    type: "Read-only public market data",
    description: "Fetches public spot klines only. Account, order, margin, futures and withdrawal endpoints are not used.",
    command: "atlas data fetch-binance --symbol BTCUSDT --quote USDT --interval 1d --limit 100 --output datasets/raw/btc.csv",
    status: "CLI available",
    tone: "neutral" as const
  },
  {
    name: "CCXT public spot",
    type: "Optional read-only market-data adapter",
    description: "Fetches native public spot OHLCV from supported exchanges. No credentials or private account/order methods are used; crypto transaction authorization remains disabled by default.",
    command: "python -m pip install -e '.[crypto]' && atlas data fetch-ccxt --exchange kraken --symbol BTC/USD --timeframe 1d --limit 100 --output datasets/raw/btcusd.csv",
    status: "Optional dependency",
    tone: "neutral" as const
  },
  {
    name: "Alpha Vantage",
    type: "Daily equity and FX data",
    description: "Daily equity and FX adapters. Requires an API key. Equity daily OHLCV is raw and unadjusted.",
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
        description="Inspect local research datasets, validation results and provenance before using them in an experiment."
        action={<StatusChip tone="neutral">Local inventory preview</StatusChip>}
      />

      <div className="callout" style={{ marginBottom: 16 }}>
        <ShieldAlert size={16} />
        Provider access is not the same as permission to redistribute or commercially use market data. Dataset rights remain unverified until reviewed.
      </div>

      <DatasetInventory localMode={process.env.NODE_ENV === "development"} />

      <div className="dataset-support-grid">
        <Panel title="Data source adapters" subtitle="Available in the Python package; connection state is reported separately.">
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th scope="col">Source</th>
                  <th scope="col">Purpose</th>
                  <th scope="col">Status</th>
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

        <div className="stack">
          <Panel title="Provenance and integrity" subtitle="Manifest verification is separate from market-data correctness.">
            <div className="dataset-info-row">
              <FileCheck2 size={17} />
              <div>
                <strong>SHA-256 manifest</strong>
                <p>Confirms that the current CSV bytes match the checksum in its sidecar.</p>
                <code>atlas data verify-manifest --input datasets/your-data.csv</code>
              </div>
            </div>
            <div className="dataset-info-row">
              <Database size={17} />
              <div>
                <strong>Corporate-action treatment</strong>
                <p>Raw equity OHLCV may not support valid return analysis across splits and distributions.</p>
                <StatusChip tone="warning">Review adjustment coverage</StatusChip>
              </div>
            </div>
          </Panel>

          <Panel title="Inventory refresh" subtitle="Regenerate after adding, replacing or removing a CSV or Parquet dataset.">
            <p className="dataset-refresh-copy">
              The dashboard reads a metadata-only JSON report created by the Python package. The API is disabled outside local development.
            </p>
            <code className="info-card-code">atlas data inventory --root datasets --output .atlas/dataset-inventory.json</code>
            <a className="text-link" href="https://github.com/mohammerd/atlas-quant/blob/main/docs/DATASET_MANIFESTS.md" target="_blank" rel="noreferrer">
              Manifest specification <ArrowRight size={13} />
            </a>
          </Panel>
        </div>
      </div>

      <footer className="page-footer">
        <span><strong>Data governance</strong> · Provenance metadata is not a trading approval.</span>
        <span>Atlas does not independently grant market-data rights.</span>
      </footer>
    </>
  );
}
