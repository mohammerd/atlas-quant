"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, CheckCircle2, Database, FileCheck2, LockKeyhole, RefreshCw, Search, ShieldAlert } from "lucide-react";
import { StatusChip } from "@/components/atlas-ui";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { DataTable, type DataTableColumn } from "@/components/ui/data-table";

type ValidationStatus = "valid" | "invalid" | "unreadable";
type ManifestStatus = "verified" | "missing" | "invalid";

type DatasetRecord = {
  id: string;
  file_name: string;
  relative_path: string;
  dataset_format?: "csv" | "parquet";
  file_size_bytes: number;
  sha256: string | null;
  instrument_ids: string[];
  asset_class: string | null;
  venues: string[];
  timeframes: string[];
  currencies: string[];
  sources: string[];
  adjustment_policies: string[];
  observations: number;
  valid_rows: number;
  start_timestamp: string | null;
  end_timestamp: string | null;
  validation_status: ValidationStatus;
  validation_issue_count: number;
  validation_issues: Array<{ code: string; message: string; row_number?: number | null }>;
  manifest_status: ManifestStatus;
  manifest_provider: string | null;
  manifest_retrieved_at: string | null;
  data_rights_status: string;
  corporate_action_coverage: string;
  manifest_adjustment_policy: string | null;
  embedded_source_csv_sha256_claim?: string | null;
  embedded_source_manifest_status_claim?: string | null;
  embedded_source_manifest_sha256_claim?: string | null;
  embedded_source_provider_claim?: string | null;
  embedded_data_rights_status_claim?: string | null;
};

type DatasetInventory = {
  schema_version: "atlas.dataset-inventory.v1";
  generated_at: string;
  root: string;
  root_exists: boolean;
  dataset_count: number;
  truncated: boolean;
  summary: {
    valid: number;
    invalid: number;
    manifest_verified: number;
    manifest_missing: number;
    manifest_invalid: number;
    data_rights_unverified: number;
  };
  datasets: DatasetRecord[];
};

type InventoryResponse =
  | { status: "available"; inventory: DatasetInventory }
  | { status: "not_generated" | "invalid_inventory" | "unavailable"; message?: string };

function formatDate(value: string | null): string {
  if (!value) return "Not recorded";
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? "Invalid timestamp"
    : date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function formatBytes(value: number): string {
  if (!Number.isFinite(value) || value < 0) return "Unknown";
  if (value < 1024) return value + " B";
  if (value < 1024 * 1024) return (value / 1024).toFixed(1) + " KB";
  return (value / (1024 * 1024)).toFixed(2) + " MB";
}

function ValidationLabel({ status }: { status: ValidationStatus }) {
  if (status === "valid") {
    return <StatusChip tone="success"><CheckCircle2 size={12} /> Valid</StatusChip>;
  }
  if (status === "invalid") {
    return <StatusChip tone="danger"><AlertTriangle size={12} /> Issues found</StatusChip>;
  }
  return <StatusChip tone="warning"><AlertTriangle size={12} /> Unreadable</StatusChip>;
}

function ManifestLabel({ status }: { status: ManifestStatus }) {
  if (status === "verified") {
    return <StatusChip tone="success"><FileCheck2 size={12} /> Checksum match</StatusChip>;
  }
  if (status === "invalid") {
    return <StatusChip tone="danger"><ShieldAlert size={12} /> Verification failed</StatusChip>;
  }
  return <StatusChip tone="warning">No manifest</StatusChip>;
}

function DatasetDetailDialog({
  dataset,
  onClose
}: {
  dataset: DatasetRecord;
  onClose: () => void;
}) {
  const dialogRef = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (dialog && !dialog.open) dialog.showModal();
  }, []);

  return (
    <dialog
      ref={dialogRef}
      className="dataset-detail-dialog"
      aria-labelledby="dataset-detail-title"
      onClose={onClose}
      onClick={(event) => {
        if (event.target === event.currentTarget) event.currentTarget.close();
      }}
    >
      <div className="dataset-detail">
        <div className="dataset-detail-heading">
          <div>
            <div className="dataset-section-kicker">Dataset record</div>
            <h3 id="dataset-detail-title">{dataset.file_name}</h3>
            <p>{dataset.relative_path} · {formatBytes(dataset.file_size_bytes)}</p>
          </div>
          <Button
            type="button"
            variant="ghost"
            size="small"
            className="inventory-close"
            onClick={() => dialogRef.current?.close()}
          >
            Close details
          </Button>
        </div>

        <div className="dataset-detail-grid">
          <div><span>SHA-256</span><code>{dataset.sha256 ?? "Unavailable"}</code></div>
          <div><span>Provider</span><strong>{dataset.manifest_provider ?? "Not recorded"}</strong></div>
          <div><span>Retrieved at</span><strong>{formatDate(dataset.manifest_retrieved_at)}</strong></div>
          <div><span>Venue / timeframe</span><strong>{dataset.venues.join(", ") || "Unknown"} · {dataset.timeframes.join(", ") || "Unknown"}</strong></div>
          <div><span>Source</span><strong>{dataset.sources.join(", ") || "Unknown"}</strong></div>
          <div><span>Adjustment policy</span><strong>{dataset.adjustment_policies.join(", ") || "Unknown"}</strong></div>
          <div><span>Corporate-action coverage</span><strong>{dataset.corporate_action_coverage}</strong></div>
          <div><span>Manifest adjustment label</span><strong>{dataset.manifest_adjustment_policy ?? "Not verified"}</strong></div>
          {dataset.dataset_format === "parquet" ? (
            <>
              <div><span>Embedded provider claim</span><strong>{dataset.embedded_source_provider_claim ?? "Not recorded"}</strong></div>
              <div><span>Embedded manifest status claim</span><strong>{dataset.embedded_source_manifest_status_claim ?? "Not recorded"}</strong></div>
              <div><span>Embedded data-rights claim</span><strong>{dataset.embedded_data_rights_status_claim ?? "Not recorded"}</strong></div>
              <div><span>Source CSV SHA-256 claim</span><code>{dataset.embedded_source_csv_sha256_claim ?? "Not recorded"}</code></div>
            </>
          ) : null}
        </div>

        <div className="dataset-rights-note">
          <ShieldAlert size={15} aria-hidden="true" />
          Data rights status is a recorded metadata field, not a provider licence review or permission to redistribute the dataset. Parquet metadata claims are shown separately and are not independently authenticated.
        </div>

        {dataset.validation_issues.length > 0 ? (
          <div className="dataset-issues">
            <h4>Validation issues ({dataset.validation_issue_count})</h4>
            {dataset.validation_issues.map((issue, index) => (
              <div className="dataset-issue" key={issue.code + "-" + index}>
                <strong>{issue.code}</strong>
                <span>{issue.message}{issue.row_number ? " · row " + issue.row_number : ""}</span>
              </div>
            ))}
            {dataset.validation_issue_count > dataset.validation_issues.length ? (
              <p>Only the first {dataset.validation_issues.length} issues are shown.</p>
            ) : null}
          </div>
        ) : (
          <div className="dataset-valid-note"><CheckCircle2 size={14} /> No validation issues were reported.</div>
        )}
      </div>
    </dialog>
  );
}

export function DatasetInventory({ localMode }: { localMode: boolean }) {
  const [response, setResponse] = useState<InventoryResponse | { status: "loading" }>(() =>
    localMode
      ? { status: "loading" }
      : {
          status: "unavailable",
          message: "The local inventory is intentionally unavailable outside local development."
        }
  );
  const [query, setQuery] = useState("");
  const [validationFilter, setValidationFilter] = useState("all");
  const [manifestFilter, setManifestFilter] = useState("all");
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const fetchInventory = useCallback(async (signal?: AbortSignal): Promise<InventoryResponse> => {
    try {
      const result = await fetch("/api/datasets", { cache: "no-store", signal });
      if (!result.ok) {
        return {
          status: "unavailable",
          message: "The local inventory endpoint is not available."
        };
      }
      return (await result.json()) as InventoryResponse;
    } catch (error) {
      return {
        status: "unavailable",
        message:
          error instanceof Error && error.name === "AbortError"
            ? "The inventory request was cancelled."
            : "Could not reach the local inventory endpoint."
      };
    }
  }, []);

  useEffect(() => {
    if (!localMode) return;
    const controller = new AbortController();
    void fetchInventory(controller.signal).then((payload) => {
      if (!controller.signal.aborted) setResponse(payload);
    });
    return () => controller.abort();
  }, [localMode, fetchInventory]);

  const refreshInventory = () => {
    setResponse({ status: "loading" });
    void fetchInventory().then(setResponse);
  };

  const inventory = response.status === "available" ? response.inventory : null;
  const filteredDatasets = useMemo(() => {
    if (!inventory) return [];
    const normalizedQuery = query.trim().toLowerCase();
    return inventory.datasets.filter((dataset) => {
      const searchable = [
        dataset.file_name,
        dataset.relative_path,
        dataset.dataset_format ?? "csv",
        dataset.asset_class ?? "",
        ...dataset.instrument_ids,
        ...dataset.venues,
        ...dataset.sources,
        dataset.manifest_provider ?? ""
      ].join(" ").toLowerCase();
      const matchesQuery = !normalizedQuery || searchable.includes(normalizedQuery);
      const matchesValidation =
        validationFilter === "all" || dataset.validation_status === validationFilter;
      const matchesManifest =
        manifestFilter === "all" || dataset.manifest_status === manifestFilter;
      return matchesQuery && matchesValidation && matchesManifest;
    });
  }, [inventory, query, validationFilter, manifestFilter]);

  const selectedDataset = inventory?.datasets.find((dataset) => dataset.id === selectedId) ?? null;

  const datasetColumns: DataTableColumn<DatasetRecord>[] = [
    {
      id: "dataset",
      header: "Dataset",
      sortValue: (dataset) => dataset.file_name,
      cell: (dataset) => (
        <>
          <button
            type="button"
            className="inventory-dataset-link"
            onClick={() => setSelectedId(selectedId === dataset.id ? null : dataset.id)}
            aria-haspopup="dialog"
            aria-label={"Open dataset details for " + dataset.file_name}
          >
            {dataset.file_name}
          </button>
          <StatusChip tone="neutral">{(dataset.dataset_format ?? "csv").toUpperCase()}</StatusChip>
          <span className="inventory-path">{dataset.relative_path}</span>
        </>
      )
    },
    {
      id: "instrument",
      header: "Instrument",
      sortValue: (dataset) => dataset.instrument_ids.join(", "),
      cell: (dataset) => (
        <>
          <span className="inventory-primary">{dataset.instrument_ids.join(", ") || "Unknown"}</span>
          <span className="inventory-secondary">{dataset.asset_class ?? "Asset class unknown"}</span>
        </>
      )
    },
    {
      id: "coverage",
      header: "Coverage",
      sortValue: (dataset) => dataset.start_timestamp ?? "",
      cell: (dataset) => (
        <>
          <span className="inventory-primary">{formatDate(dataset.start_timestamp).split(",")[0]}</span>
          <span className="inventory-secondary">to {formatDate(dataset.end_timestamp).split(",")[0]}</span>
        </>
      )
    },
    {
      id: "rows",
      header: "Rows",
      className: "numeric",
      sortValue: (dataset) => dataset.observations,
      cell: (dataset) => dataset.observations.toLocaleString()
    },
    {
      id: "validation",
      header: "Validation",
      sortValue: (dataset) => dataset.validation_status,
      cell: (dataset) => <ValidationLabel status={dataset.validation_status} />
    },
    {
      id: "manifest",
      header: "Manifest",
      sortValue: (dataset) => dataset.manifest_status,
      cell: (dataset) => <ManifestLabel status={dataset.manifest_status} />
    },
    {
      id: "rights",
      header: "Rights",
      sortValue: (dataset) => dataset.data_rights_status,
      cell: (dataset) => <StatusChip tone="warning">{dataset.data_rights_status}</StatusChip>
    }
  ];

  if (!localMode) {
    return (
      <section className="dataset-inventory-panel">
        <div className="dataset-inventory-heading">
          <div>
            <h2 className="dataset-inventory-title">Dataset inventory</h2>
            <p className="dataset-inventory-subtitle">
              Private local file metadata is not served by production deployments.
            </p>
          </div>
          <StatusChip tone="neutral">Local development only</StatusChip>
        </div>
        <div className="inventory-empty">
          <div className="inventory-empty-icon"><LockKeyhole size={18} /></div>
          <h3>Local inventory endpoint disabled</h3>
          <p>Authenticated read-only access is required before private datasets can be exposed outside this machine.</p>
        </div>
      </section>
    );
  }

  return (
    <section className="dataset-inventory-panel" aria-labelledby="dataset-inventory-title">
      <div className="dataset-inventory-heading">
        <div>
          <div className="dataset-section-kicker">Research data</div>
          <h2 className="dataset-inventory-title" id="dataset-inventory-title">Dataset inventory</h2>
          <p className="dataset-inventory-subtitle">
            Canonical CSV files discovered locally, with validation and manifest integrity status.
          </p>
        </div>
        <div className="dataset-inventory-actions">
          {inventory ? (
            <span className="inventory-generated">Scanned {formatDate(inventory.generated_at)}</span>
          ) : null}
          <Button
            type="button"
            variant="outline"
            size="small"
            className="inventory-refresh"
            onClick={refreshInventory}
            disabled={response.status === "loading"}
          >
            <RefreshCw size={14} aria-hidden="true" />
            Refresh inventory
          </Button>
        </div>
      </div>

      {response.status === "loading" ? (
        <div className="inventory-loading" role="status" aria-live="polite" aria-busy="true">
          <span className="sr-only">Loading local dataset inventory…</span>
          <div className="inventory-loading-grid">
            {[0, 1, 2, 3].map((item) => (
              <div className="inventory-loading-card" key={item}>
                <Skeleton className="inventory-skeleton-label" />
                <Skeleton className="inventory-skeleton-value" />
                <Skeleton className="inventory-skeleton-caption" />
              </div>
            ))}
          </div>
          <Skeleton className="inventory-skeleton-table" />
        </div>
      ) : null}

      {response.status === "not_generated" ? (
        <div className="inventory-empty">
          <div className="inventory-empty-icon"><Database size={18} /></div>
          <h3>Inventory has not been generated</h3>
          <p>Scan your local datasets with the Atlas CLI. The report contains metadata only; it does not copy CSV observations into the dashboard.</p>
          <code className="inventory-command">atlas data inventory --root datasets --output .atlas/dataset-inventory.json</code>
          <p className="inventory-hint">Run this command from the repository root, then refresh this panel.</p>
        </div>
      ) : null}

      {response.status === "unavailable" || response.status === "invalid_inventory" ? (
        <div className="inventory-error" role="alert">
          <AlertTriangle size={16} />
          <span>{response.message ?? "The inventory report is unavailable."}</span>
          <Button type="button" variant="outline" size="small" onClick={refreshInventory}>Retry</Button>
        </div>
      ) : null}

      {inventory ? (
        <>
          <div className="inventory-summary-grid" aria-label="Dataset inventory summary">
            <div className="inventory-summary-item">
              <span>Total datasets</span>
              <strong>{inventory.dataset_count}</strong>
              <small>{inventory.root_exists ? inventory.root : "Dataset directory not found"}</small>
            </div>
            <div className="inventory-summary-item">
              <span>Validation passed</span>
              <strong>{inventory.summary.valid}</strong>
              <small>{inventory.summary.invalid} need attention</small>
            </div>
            <div className="inventory-summary-item">
              <span>Manifest checksum match</span>
              <strong>{inventory.summary.manifest_verified}</strong>
              <small>{inventory.summary.manifest_missing + inventory.summary.manifest_invalid} missing or invalid</small>
            </div>
            <div className="inventory-summary-item">
              <span>Rights unverified</span>
              <strong>{inventory.summary.data_rights_unverified}</strong>
              <small>Remain unverified</small>
            </div>
          </div>

          {inventory.truncated ? (
            <div className="inventory-truncated" role="status">
              <AlertTriangle size={14} />
              The scan reached its file limit. Increase --max-files to inspect the remaining CSV files.
            </div>
          ) : null}

          <div className="inventory-toolbar">
            <label className="inventory-search">
              <Search size={15} />
              <Input
                type="search"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="Search datasets or instruments"
                aria-label="Search datasets or instruments"
              />
            </label>
            <label className="inventory-filter">
              <span>Validation</span>
              <Select value={validationFilter} onChange={(event) => setValidationFilter(event.target.value)}>
                <option value="all">All</option>
                <option value="valid">Valid</option>
                <option value="invalid">Issues found</option>
                <option value="unreadable">Unreadable</option>
              </Select>
            </label>
            <label className="inventory-filter">
              <span>Manifest</span>
              <Select value={manifestFilter} onChange={(event) => setManifestFilter(event.target.value)}>
                <option value="all">All</option>
                <option value="verified">Verified</option>
                <option value="missing">Missing</option>
                <option value="invalid">Verification failed</option>
              </Select>
            </label>
          </div>

          <div className="inventory-results-meta" role="status" aria-live="polite">
            <span>Showing <strong>{filteredDatasets.length}</strong> of <strong>{inventory.datasets.length}</strong> datasets</span>
            <span>{query || validationFilter !== "all" || manifestFilter !== "all" ? "Filters applied" : "All local inventory records"}</span>
          </div>

          {filteredDatasets.length === 0 ? (
            <div className="inventory-no-results" role="status">
              <div className="inventory-no-results-copy">
                <Search size={18} aria-hidden="true" />
                <div>
                  <strong>{inventory.dataset_count === 0 ? "No datasets discovered" : "No matching datasets"}</strong>
                  <span>{inventory.dataset_count === 0
                    ? "Generate the local inventory after adding canonical CSV or Parquet files."
                    : "Try another search term or clear the selected filters."}</span>
                </div>
              </div>
              {inventory.dataset_count > 0 ? (
                <Button
                  type="button"
                  variant="ghost"
                  size="small"
                  onClick={() => {
                    setQuery("");
                    setValidationFilter("all");
                    setManifestFilter("all");
                  }}
                >
                  Clear filters
                </Button>
              ) : null}
            </div>
          ) : (
            <DataTable
              rows={filteredDatasets}
              columns={datasetColumns}
              getRowId={(dataset) => dataset.id}
              rowClassName={(dataset) => selectedId === dataset.id ? "selected" : ""}
              tableClassName="inventory-table"
              wrapperClassName="inventory-table-wrap"
              ariaLabel="Dataset inventory records"
            />
          )}

          {selectedDataset ? (
            <DatasetDetailDialog dataset={selectedDataset} onClose={() => setSelectedId(null)} />
          ) : null}
        </>
      ) : null}
    </section>
  );
}

