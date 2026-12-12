import { ArrowRight, BookOpen, ChartNoAxesCombined, FlaskConical, GitBranch } from "lucide-react";
import Link from "next/link";
import { EmptyState, PageHeader, Panel, StatusChip } from "@/components/atlas-ui";

const workflows = [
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
  }
];

export default function ExperimentsPage() {
  return (
    <>
      <PageHeader
        eyebrow="Workspace / Research"
        title="Experiments"
        description="Explore the research workflows currently implemented in the Atlas Python package."
        action={<StatusChip tone="neutral">Run history not connected</StatusChip>}
      />

      <div className="callout" style={{ marginBottom: 18 }}>
        <BookOpen size={16} />
        These workflows are research tools, not portfolio instructions. Classification accuracy is not a return forecast or evidence of profitability.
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
                <StatusChip tone="success">CLI available</StatusChip>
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
        <Panel title="Experiment history" subtitle="No dashboard API or experiment store is connected in this release">
          <EmptyState
            icon={FlaskConical}
            title="No experiment runs recorded"
            description="Run results are currently emitted by the Python CLI. Persistent experiment tracking, artifacts and comparison views will be added after the dashboard is connected to the research service."
            link={{ href: "/datasets", label: "Review data requirements" }}
          />
        </Panel>
      </div>

      <footer className="page-footer">
        <span><strong>Model training</strong> · LightGBM is tabular supervised learning, not LLM fine-tuning.</span>
        <Link href="/compliance" className="text-link">Governance policy <ArrowRight size={12} /></Link>
      </footer>
    </>
  );
}
