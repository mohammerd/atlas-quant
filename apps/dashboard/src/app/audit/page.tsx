import { FileSearch, ShieldAlert } from "lucide-react";
import { EmptyState, PageHeader, Panel, StatusChip } from "@/components/atlas-ui";

export default function AuditPage() {
  return (
    <>
      <PageHeader
        eyebrow="Governance / Audit"
        title="Audit trail"
        description="A future view for traceable dataset changes, experiment configurations and governance decisions."
        action={<StatusChip tone="warning">Not connected</StatusChip>}
      />

      <div className="callout" style={{ marginBottom: 18 }}>
        <ShieldAlert size={16} />
        Dataset manifests are integrity metadata, not signed audit attestations. An audit log must be append-only, access-controlled and independently reviewable before being treated as evidence.
      </div>

      <Panel title="Recorded events" subtitle="No event store is configured in this dashboard preview">
        <EmptyState
          icon={FileSearch}
          title="No audit events available"
          description="The current Python package writes dataset provenance sidecars. It does not yet maintain an authenticated, append-only event log for user actions, review decisions or experiment lifecycle events."
        />
      </Panel>
    </>
  );
}
