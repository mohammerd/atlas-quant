import { ArrowRight, BookOpen, ChartNoAxesCombined, FlaskConical, GitBranch, ShieldAlert, Wallet } from "lucide-react";
import Link from "next/link";
import { ExperimentWorkspace } from "@/components/experiment-workspace";
import { PageHeader, Panel, StatusChip } from "@/components/atlas-ui";

const workflows = [
  {
    name: "Multi-asset portfolio baseline",
    description: "Synchronizes multiple instruments on exact shared timestamps, applies fixed long-only weights, leaves unallocated capital in cash and charges estimated rebalance costs.",
    command: "atlas research portfolio-backtest --input AAA=datasets/aaa.csv --input BBB=datasets/bbb.parquet",
    icon: ChartNoAxesCombined,
    tag: "Static weights · paper research"
  },
  {
    name: "Long-only baseline backtest",
    description: "Moving-average trend baseline compared with buy-and-hold. Uses delayed next-bar execution, configurable fees and slippage, and long/cash allocations only.",
    command: "atlas research backtest --input datasets/your-instrument.csv",
    icon: ChartNoAxesCombined,
    tag: "Historical simulation"
  },
  {
    name: "LightGBM direction experiment",
    description: "Point-in-time OHLC features and chronological train, validation and held-out test partitions. Validation-only early stopping and a training-period majority-class baseline.",
    command: "atlas research train-lightgbm --input datasets/your-instrument.csv",
    icon: FlaskConical,
    tag: "Supervised tabular model"
  },
  {
    name: "Expanding walk-forward evaluation",
    description: "Multiple chronological out-of-sample windows, purged label boundaries, fold-level metrics and a training-period baseline.",
    command: "atlas research walk-forward-lightgbm --input datasets/your-instrument.csv",
    icon: GitBranch,
    tag: "Out-of-sample diagnostics"
  },
  {
    name: "Gated paper simulation",
    description: "Run a long-only strategy through the independent risk and instrument-eligibility gates, then inspect next-bar simulated fills and the saved portfolio ledger.",
    command: "atlas research paper-simulate --input datasets/your-instrument.csv --account-id paper-demo-001",
    icon: Wallet,
    tag: "Paper only · no live orders"
  }
];

export default function ExperimentsPage() {
  return (
    <>
      <PageHeader
        eyebrow="Workspace / Research"
        title="Experiments"
        description="Review quantitative research and paper simulation runs, inspect their assumptions and trace results back to the exact input dataset."
        action={<StatusChip tone="neutral">Research only · no execution</StatusChip>}
      />

      <div className="callout" style={{ marginBottom: 16 }}>
        <ShieldAlert size={16} />
        Historical experiments do not produce live signals, investment recommendations, instrument approvals or transaction instructions. Metrics describe only the data and evaluation procedure recorded for each run.
      </div>

      <ExperimentWorkspace localMode={process.env.NODE_ENV === "development"} />

      <div className="experiment-methods-heading">
        <div>
          <div className="dataset-section-kicker">Available research methods</div>
          <h2>Research workflows</h2>
          <p>Implemented in the Atlas Python package. Each completed run is saved as a local, immutable JSON artefact.</p>
        </div>
      </div>

      <div className="section-grid">
        {workflows.map((workflow) => {
          const Icon = workflow.icon;
          return (
            <section className="info-card" key={workflow.name}>
              <div className="info-card-head">
                <div className="connector-main">
                  <div className="metric-icon green"><Icon size={16} /></div>
                  <div className="info-card-title">{workflow.name}</div>
                </div>
                <StatusChip tone="neutral">CLI available</StatusChip>
              </div>
              <p className="info-card-copy">{workflow.description}</p>
              <code className="info-card-code">{workflow.command}</code>
              <div style={{ marginTop: 13 }}>
                <StatusChip tone="neutral">{workflow.tag}</StatusChip>
              </div>
            </section>
          );
        })}
      </div>

      <div style={{ marginTop: 16 }}>
        <Panel title="Run integrity" subtitle="Every saved result is linked to its data and configuration.">
          <div className="experiment-integrity-checks">
            <div><BookOpen size={15} /><span>Evaluation method and parameters are stored with the run.</span></div>
            <div><ShieldAlert size={15} /><span>Dataset SHA-256 is recorded; a matching checksum does not prove data rights or correctness.</span></div>
            <div><GitBranch size={15} /><span>Code revision is recorded when supplied by the execution environment.</span></div>
          </div>
        </Panel>
      </div>

      <footer className="page-footer">
        <span><strong>Research discipline</strong> · Compare out-of-sample results, baselines and validation windows.</span>
        <Link href="/datasets" className="text-link">Dataset integrity <ArrowRight size={12} /></Link>
      </footer>
    </>
  );
}
