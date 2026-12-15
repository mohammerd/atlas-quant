import { AlertTriangle, FileCheck2, LockKeyhole, ShieldCheck } from "lucide-react";
import { PageHeader, Panel, StatusChip } from "@/components/atlas-ui";

const policyRows = [
  {
    name: "Live order routing",
    detail: "No broker credentials, order endpoint or transaction execution service is connected to Atlas.",
    status: "Disabled",
    tone: "success" as const
  },
  {
    name: "FX transaction authorization",
    detail: "Disabled by default. A future instrument and contract review must address sarf, settlement and possession requirements.",
    status: "Disabled",
    tone: "success" as const
  },
  {
    name: "Crypto spot transaction authorization",
    detail: "Cash-funded spot-only policy enabled. Per-instrument review is optional by default and can be required by configuration; futures, perpetuals and other derivatives remain blocked.",
    status: "Spot only · cash funded",
    tone: "warning" as const
  },
  {
    name: "Equity instrument approval",
    detail: "Requires a current instrument-specific Shariah review under a methodology approved by a qualified adviser.",
    status: "Review required",
    tone: "warning" as const
  },
  {
    name: "Data redistribution rights",
    detail: "Dataset manifests record provenance but cannot grant provider entitlements or commercial redistribution rights.",
    status: "Unverified by default",
    tone: "warning" as const
  }
];

export default function CompliancePage() {
  return (
    <>
      <PageHeader
        eyebrow="Governance / Policy"
        title="Compliance controls"
        description="A view of Atlas's current software policy boundaries and outstanding governance work."
        action={<StatusChip tone="warning">Draft policy</StatusChip>}
      />

      <div className="callout" style={{ marginBottom: 18 }}>
        <AlertTriangle size={16} />
        The software checks in Atlas are engineering controls only. They are not a fatwa, do not determine whether an asset is halal, and do not replace a qualified Shariah adviser.
      </div>

      <div className="overview-grid">
        <Panel title="Transaction and data controls" subtitle="Default policy posture">
          <div className="policy-summary">
            <StatusChip tone="success"><LockKeyhole size={11} /> Live execution disabled</StatusChip>
            <StatusChip tone="warning">Equity review required</StatusChip>
            <StatusChip tone="warning">Data rights unverified</StatusChip>
          </div>
          {policyRows.map((row) => (
            <div className="policy-row" key={row.name}>
              <div>
                <div className="policy-name">{row.name}</div>
                <div className="policy-detail">{row.detail}</div>
              </div>
              <StatusChip tone={row.tone}>{row.status}</StatusChip>
            </div>
          ))}
        </Panel>

        <div className="stack">
          <Panel title="Governance evidence" subtitle="Current project documents">
            <div className="governance-list">
              <div className="governance-item">
                <div className="governance-icon"><FileCheck2 size={14} /></div>
                <div>
                  <div className="governance-label">Shariah compliance charter</div>
                  <div className="governance-description">Engineering draft pending qualified adviser review.</div>
                  <div style={{ marginTop: 6 }}><StatusChip tone="warning">Draft</StatusChip></div>
                </div>
              </div>
              <div className="governance-item">
                <div className="governance-icon"><ShieldCheck size={14} /></div>
                <div>
                  <div className="governance-label">Fail-closed policy engine</div>
                  <div className="governance-description">Enforces required review evidence and validates any review record supplied for a proposal.</div>
                  <div style={{ marginTop: 6 }}><StatusChip tone="success">Implemented</StatusChip></div>
                </div>
              </div>
              <div className="governance-item">
                <div className="governance-icon"><LockKeyhole size={14} /></div>
                <div>
                  <div className="governance-label">Execution isolation</div>
                  <div className="governance-description">No live trading integration exists in this release.</div>
                  <div style={{ marginTop: 6 }}><StatusChip tone="success">No execution path</StatusChip></div>
                </div>
              </div>
            </div>
          </Panel>
          <Panel title="Important distinction" subtitle="What a policy pass means">
            <p className="info-card-copy" style={{ marginTop: 0 }}>
              A local policy pass means only that the configured software checks passed for the proposal and any review evidence required or supplied. The system does not authenticate a scholar&apos;s signature, independently verify an issuer&apos;s financial statements, or issue religious rulings.
            </p>
          </Panel>
        </div>
      </div>

      <footer className="page-footer">
        <span><strong>Governance</strong> · Default deny where evidence is missing or uncertain.</span>
        <span>Not a religious ruling or legal opinion.</span>
      </footer>
    </>
  );
}
