import { readFile } from "node:fs/promises";
import { isAbsolute, resolve } from "node:path";
import { headers } from "next/headers";
import { NextResponse } from "next/server";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const LOCAL_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]"]);
const NO_STORE = { "Cache-Control": "no-store, max-age=0" };

function isLocalHost(value: string | null): boolean {
  if (!value) return false;
  try {
    const hostname = value.includes("://")
      ? new URL(value).hostname.toLowerCase()
      : value.toLowerCase().replace(/:\\d+$/, "");
    return LOCAL_HOSTS.has(hostname);
  } catch {
    return false;
  }
}

function isInventoryPayload(value: unknown): value is {
  schema_version: string;
  generated_at: string;
  dataset_count: number;
  summary: Record<string, number>;
  datasets: unknown[];
} {
  if (typeof value !== "object" || value === null) return false;
  const candidate = value as Record<string, unknown>;
  return (
    candidate.schema_version === "atlas.dataset-inventory.v1" &&
    typeof candidate.generated_at === "string" &&
    typeof candidate.dataset_count === "number" &&
    typeof candidate.summary === "object" &&
    candidate.summary !== null &&
    Array.isArray(candidate.datasets) &&
    candidate.dataset_count === candidate.datasets.length
  );
}

export async function GET() {
  // This metadata endpoint is intentionally local-development-only until the
  // dashboard has authenticated, role-aware read access to private research.
  if (process.env.NODE_ENV !== "development") {
    return new NextResponse(null, { status: 404 });
  }

  const requestHeaders = await headers();
  if (!isLocalHost(requestHeaders.get("host"))) {
    return new NextResponse(null, { status: 404 });
  }

  const origin = requestHeaders.get("origin");
  if (origin && !isLocalHost(origin)) {
    return new NextResponse(null, { status: 404 });
  }

  const configuredPath = process.env.ATLAS_DATA_INVENTORY_PATH;
  const inventoryPath = configuredPath
    ? isAbsolute(configuredPath)
      ? configuredPath
      : resolve(process.cwd(), configuredPath)
    : resolve(process.cwd(), "../../.atlas/dataset-inventory.json");

  try {
    const raw = await readFile(inventoryPath, "utf8");
    const parsed: unknown = JSON.parse(raw);
    if (!isInventoryPayload(parsed)) {
      return NextResponse.json(
        { status: "invalid_inventory", message: "The inventory report has an unsupported structure." },
        { status: 503, headers: NO_STORE }
      );
    }

    return NextResponse.json(
      { status: "available", inventory: parsed },
      { headers: NO_STORE }
    );
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") {
      return NextResponse.json(
        {
          status: "not_generated",
          message: "Generate the local dataset inventory with the Atlas CLI."
        },
        { headers: NO_STORE }
      );
    }

    return NextResponse.json(
      { status: "unavailable", message: "The local inventory report could not be read." },
      { status: 503, headers: NO_STORE }
    );
  }
}
