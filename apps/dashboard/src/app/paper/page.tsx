import { PageHeader, StatusChip } from "@/components/atlas-ui";
import { ExperimentWorkspace } from "@/components/experiment-workspace";

export default function PaperPortfolioPage() {
  return (
    <>
      <PageHeader
        eyebrow="Workspace / Paper portfolio"
        title="Paper portfolio"
        description="Review saved local portfolio simulations, cash and position snapshots, simulated fills and the independent pre-trade decisions behind every accepted or rejected proposal."
        action={<StatusChip tone="neutral">Paper only · no live orders</StatusChip>}
      />
      <div className="callout" style={{ marginBottom: 16 }}>
        All balances and fills are simulated from historical bars. Each saved row is a separate replay; runs are not combined into one current account. This workspace does not connect to a broker or exchange account, and software checks do not establish external approval.
      </div>
      <ExperimentWorkspace localMode={process.env.NODE_ENV === "development"} paperOnly />
    </>
  );
}
