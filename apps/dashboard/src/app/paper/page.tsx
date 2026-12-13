import { PageHeader, StatusChip } from "@/components/atlas-ui";
import { PaperWorkspace } from "@/components/paper-workspace";

export default function PaperPage() {
  return (
    <>
      <PageHeader
        eyebrow="Workspace / Paper"
        title="Paper portfolio"
        description="Inspect local simulated balances, positions, order states and independent review decisions."
        action={<StatusChip tone="neutral">Paper only · execution disabled</StatusChip>}
      />
      <PaperWorkspace localMode={process.env.NODE_ENV === "development"} />
      <footer className="page-footer">
        <span><strong>Atlas paper ledger</strong> · Local SQLite account projection</span>
        <span>No live broker or exchange account is connected</span>
      </footer>
    </>
  );
}
