import { AlertTriangle, FileCheck2, LockKeyhole, ShieldCheck } from "lucide-react";
import { PageHeader, Panel, StatusChip } from "@/components/atlas-ui";

const policyRows = [
  {
    name: "Broker and order access",
    detail: "No broker credentials, private exchange account methods, order endpoints or fund-transfer service are connected.",
    status: "Disabled",
    tone: "success" as const
  },
  {
    name: "FX settlement",
    detail: "FX transaction simulation is disabled. The current connector returns reference rates only; there is no multi-currency ledger or verified debit/credit evidence.",
    status: "Disabled",
    tone: "success" as const
  },
  {
    name: "Crypto spot research",
    detail: "Cash-funded spot research is available by default. A per-instrument review can be required by configuration; no token or venue is blanket-approved.",
    status: "Spot only · cash funded",
    tone: "warning" as const
  },
  {
    name: "Equity instrument evidence",
    detail: "Paper replay requires current, exact-instrument review evidence in addition to the separate US-equity dataset readiness bundle.",
    status: "Review required",
    tone: "warning" as const
  },
  {
    name: "Market-data usage rights",
    detail: "Dataset manifests record provenance but cannot grant provider entitlements, commercial-use rights or redistribution permission.",
    status: "Unverified by default",
    tone: "warning" as const
  }
];

export default function InstrumentReviewPage() {
  return (
    <>
      <PageHeader
        eyebrow="Controls / Instrument review"
        title="Instrument eligibility"
        description="Inspect the current software controls, the evidence they require and the capabilities that remain disabled."
        action={<StatusChip tone="warning">Review evidence pending</StatusChip>}
      />

      <div className="callout" style={{ marginBottom: 18 }}>
        <AlertTriangle size={16} />
        A software pass means only that the configured checks passed for that proposal. It does not independently authenticate a reviewer, verify every market or contract term, or establish that an instrument is suitable for every investor.
      </div>

      <div className="overview-grid">
        <Panel title="Instrument and transaction controls" subtitle="Current default policy posture">
          <div className="policy-summary">
            <StatusChip tone="success"><LockKeyhole size={11} /> Live execution disabled</StatusChip>
            <StatusChip tone="warning">Equity evidence required</StatusChip>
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
          <Panel title="Evidence controls" subtitle="What the current implementation checks">
            <div className="governance-list">
              <div className="governance-item">
                <div className="governance-icon"><FileCheck2 size={14} /></div>
                <div>
                  <div className="governance-label">Exact-instrument review</div>
                  <div className="governance-description">Validates instrument identity, transaction scope, review status, methodology reference and effective dates.</div>
                  <div style={{ marginTop: 6 }}><StatusChip tone="warning">External evidence required</StatusChip></div>
                </div>
              </div>
              <div className="governance-item">
                <div className="governance-icon"><ShieldCheck size={14} /></div>
                <div>
                  <div className="governance-label">Fail-closed policy engine</div>
                  <div className="governance-description">Missing, expired, mismatched or disabled-scope evidence blocks a paper proposal.</div>
                  <div style={{ marginTop: 6 }}><StatusChip tone="success">Implemented</StatusChip></div>
                </div>
              </div>
              <div className="governance-item">
                <div className="governance-icon"><LockKeyhole size={14} /></div>
                <div>
                  <div className="governance-label">Execution isolation</div>
                  <div className="governance-description">No live trading, account access or movement-of-funds integration exists in this release.</div>
                  <div style={{ marginTop: 6 }}><StatusChip tone="success">No execution path</StatusChip></div>
                </div>
              </div>
            </div>
          </Panel>

          <Panel title="Interpretation" subtitle="What a successful check does—and does not—mean">
            <p className="info-card-copy" style={{ marginTop: 0 }}>
              A local eligibility result records the outcome of the configured software rules and the evidence supplied to them. It does not authenticate external documents, verify live ownership or settlement, assess every venue-specific term, or predict investment performance.
            </p>
          </Panel>
        </div>
      </div>

      <footer className="page-footer">
        <span><strong>Instrument controls</strong> · Missing or uncertain evidence remains blocked.</span>
        <span>Research-only · No live execution</span>
      </footer>
    </>
  );
}
