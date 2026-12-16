import { readdir, readFile, stat } from "node:fs/promises";
import { isAbsolute, resolve } from "node:path";
import { headers } from "next/headers";
import { NextResponse } from "next/server";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const LOCAL_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]"]);
const NO_STORE = { "Cache-Control": "no-store, max-age=0" };
const RUN_FILE_PATTERN = /^\d{8}T\d{6}Z-[a-f0-9]{12}\.json$/;
const MAX_RUNS = 100;
const MAX_ARTIFACT_BYTES = 5 * 1024 * 1024;

function isLocalHost(value: string | null): boolean {
  if (!value) return false;
  try {
    const url = new URL(value.includes("://") ? value : "http://" + value);
    return LOCAL_HOSTS.has(url.hostname.toLowerCase());
  } catch {
    return false;
  }
}

function isLocalRequest(host: string | null, origin: string | null): boolean {
  return isLocalHost(host) && (!origin || isLocalHost(origin));
}

function runsDirectory(): string {
  const configured = process.env.ATLAS_RUNS_DIR;
  return configured
    ? isAbsolute(configured)
      ? configured
      : resolve(process.cwd(), configured)
    : resolve(process.cwd(), "../../.atlas/runs");
}

type RunRecordPayload = {
  schema_version: "atlas.experiment-run.v1";
  run_id: string;
  created_at: string;
  command: string;
  experiment: string;
  status: string;
  dataset: Record<string, unknown>;
  summary: Record<string, unknown>;
  result: Record<string, unknown>;
};

type PortfolioRunRecordPayload = {
  schema_version: "atlas.portfolio-experiment-run.v1";
  run_id: string;
  created_at: string;
  command: "portfolio-backtest";
  status: string;
  datasets: Record<string, unknown>[];
  summary: Record<string, unknown>;
  result: Record<string, unknown>;
};

function isRunRecord(value: unknown): value is RunRecordPayload | PortfolioRunRecordPayload {
  if (typeof value !== "object" || value === null) return false;
  const candidate = value as Record<string, unknown>;
  const hasCommonFields =
    typeof candidate.run_id === "string" &&
    typeof candidate.created_at === "string" &&
    candidate.status === "completed" &&
    typeof candidate.summary === "object" &&
    candidate.summary !== null &&
    !Array.isArray(candidate.summary) &&
    typeof candidate.result === "object" &&
    candidate.result !== null &&
    !Array.isArray(candidate.result);

  if (!hasCommonFields) return false;
  if (candidate.schema_version === "atlas.experiment-run.v1") {
    return (
      ["backtest", "train-lightgbm", "walk-forward-lightgbm", "paper-simulate"].includes(String(candidate.command)) &&
      typeof candidate.experiment === "string" &&
      typeof candidate.dataset === "object" &&
      candidate.dataset !== null &&
      !Array.isArray(candidate.dataset)
    );
  }
  return (
    candidate.schema_version === "atlas.portfolio-experiment-run.v1" &&
    candidate.command === "portfolio-backtest" &&
    Array.isArray(candidate.datasets) &&
    candidate.datasets.length >= 2 &&
    candidate.datasets.every((item) => typeof item === "object" && item !== null && !Array.isArray(item))
  );
}

export async function GET() {
  if (process.env.NODE_ENV !== "development") {
    return new NextResponse(null, { status: 404 });
  }

  const requestHeaders = await headers();
  if (!isLocalRequest(requestHeaders.get("host"), requestHeaders.get("origin"))) {
    return new NextResponse(null, { status: 404 });
  }

  try {
    const directory = runsDirectory();
    const entries = await readdir(directory, { withFileTypes: true });
    const candidates = entries
      .filter((entry) => entry.isFile() && RUN_FILE_PATTERN.test(entry.name))
      .map((entry) => entry.name)
      .sort((left, right) => right.localeCompare(left))
      .slice(0, MAX_RUNS);

    const runs: Record<string, unknown>[] = [];
    let invalidArtifacts = 0;

    for (const name of candidates) {
      try {
        const path = resolve(directory, name);
        const details = await stat(path);
        if (details.size > MAX_ARTIFACT_BYTES) {
          invalidArtifacts += 1;
          continue;
        }
        const parsed: unknown = JSON.parse(await readFile(path, "utf8"));
        if (!isRunRecord(parsed) || parsed.run_id + ".json" !== name) {
          invalidArtifacts += 1;
          continue;
        }

        if (parsed.schema_version === "atlas.experiment-run.v1") {
          const dataset = parsed.dataset;
          const result = parsed.result as Record<string, unknown>;
          const finalSnapshot =
            typeof result.final_snapshot === "object" &&
            result.final_snapshot !== null &&
            !Array.isArray(result.final_snapshot)
              ? result.final_snapshot as Record<string, unknown>
              : {};
          const positions = Array.isArray(finalSnapshot.positions) ? finalSnapshot.positions : [];
          const cashBalances = Array.isArray(finalSnapshot.cash_balances) ? finalSnapshot.cash_balances : [];
          const reservedCashCurrencyCount = cashBalances.filter((entry) => {
            if (typeof entry !== "object" || entry === null || Array.isArray(entry)) return false;
            const amount = String((entry as Record<string, unknown>).reserved_amount ?? "0");
            return /^\d+(?:\.\d+)?$/.test(amount) && /[1-9]/.test(amount);
          }).length;
          runs.push({
            run_id: parsed.run_id,
            created_at: parsed.created_at,
            command: parsed.command,
            experiment: parsed.experiment,
            status: parsed.status,
            instrument_id: dataset.instrument_id ?? "Unknown",
            asset_class: dataset.asset_class ?? "Unknown",
            dataset_file: dataset.file_name ?? "Unknown",
            dataset_sha256: dataset.sha256 ?? null,
            observation_count: dataset.observations ?? 0,
            manifest_status: dataset.manifest_status ?? "missing",
            data_rights_status: dataset.data_rights_status ?? "unverified",
            base_currency: parsed.command === "paper-simulate" && typeof finalSnapshot.base_currency === "string"
              ? finalSnapshot.base_currency
              : null,
            open_position_count: parsed.command === "paper-simulate" ? positions.length : null,
            reserved_cash_currency_count: parsed.command === "paper-simulate" ? reservedCashCurrencyCount : null,
            summary: parsed.summary
          });
        } else {
          const inputIds = parsed.datasets.map((dataset) => String(dataset.instrument_id ?? "Unknown"));
          const result = parsed.result as Record<string, unknown>;
          const portfolio = result.portfolio as Record<string, unknown> | undefined;
          const alignment = portfolio?.alignment as Record<string, unknown> | undefined;
          runs.push({
            run_id: parsed.run_id,
            created_at: parsed.created_at,
            command: parsed.command,
            experiment: "Multi-asset portfolio baseline",
            status: parsed.status,
            instrument_id: inputIds.length + " instruments",
            asset_class: "Multi-asset",
            dataset_file: inputIds.length + " input datasets",
            dataset_sha256: null,
            observation_count: typeof alignment?.common_timestamps === "number"
              ? alignment.common_timestamps
              : 0,
            manifest_status: "per-input",
            data_rights_status: "review each input",
            summary: parsed.summary
          });
        }
      } catch {
        invalidArtifacts += 1;
      }
    }

    return NextResponse.json(
      {
        status: "available",
        generated_at: new Date().toISOString(),
        run_count: runs.length,
        truncated: entries.filter((entry) => entry.isFile() && RUN_FILE_PATTERN.test(entry.name)).length > MAX_RUNS,
        invalid_artifacts: invalidArtifacts,
        runs
      },
      { headers: NO_STORE }
    );
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") {
      return NextResponse.json(
        { status: "not_generated", message: "No experiment run artefacts have been saved yet." },
        { headers: NO_STORE }
      );
    }
    return NextResponse.json(
      { status: "unavailable", message: "The local experiment run store could not be read." },
      { status: 503, headers: NO_STORE }
    );
  }
}
