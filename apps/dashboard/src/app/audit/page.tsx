import { FileSearch, ShieldAlert } from "lucide-react";
import { EmptyState, PageHeader, Panel, StatusChip } from "@/components/atlas-ui";

export default function AuditPage() {
  return (
    <>
      <PageHeader
        eyebrow="Governance / Audit"
        title="Audit trail"
        description="Review the integrity evidence recorded by local paper simulations and understand which workspace-wide audit capabilities are not part of V1."
        action={<StatusChip tone="neutral">Local ledger evidence</StatusChip>}
      />

      <div className="callout" style={{ marginBottom: 18 }}>
        <ShieldAlert size={16} />
        The SQLite hash chain is a local integrity check, not tamper-proof or independently hosted audit storage. Dataset manifests are provenance metadata, not signed audit attestations.
      </div>

      <div className="stack">
        <Panel title="Paper ledger audit evidence" subtitle="Available in each saved paper-simulation record">
          <EmptyState
            icon={FileSearch}
            title="Per-run audit-chain verification is implemented"
            description="A paper simulation stores its pre-trade decisions, order and fill events in the local SQLite ledger. Its saved run record includes the result of verifying that account's hash chain. Open a paper record to inspect the gate decisions and verification result."
            link={{ href: "/paper", label: "Review paper portfolio records" }}
          />
        </Panel>

        <Panel title="Forward strategy observations" subtitle="Local JSONL evidence; not loaded into this dashboard">
          <EmptyState
            icon={FileSearch}
            title="Read-only forward observer available"
            description="The CLI can capture supervised daily equity snapshots and shadow strategy weights under .atlas/observations. Verify a record with atlas research verify-observation. This observer does not run instrument-eligibility or risk gates and does not create paper orders or fills."
          />
        </Panel>

        <Panel title="Workspace-wide event timeline" subtitle="Not implemented in local V1">
          <EmptyState
            icon={FileSearch}
            title="No central audit timeline"
            description="V1 does not provide an authenticated event stream for user actions, dataset mutations, adviser-review changes or dashboard access. Those require a separate access-controlled audit service before any remote multi-user deployment."
          />
        </Panel>
      </div>
    </>
  );
}
