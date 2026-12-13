import { lstat, readFile } from "node:fs/promises";
import { isAbsolute, resolve } from "node:path";
import { headers } from "next/headers";
import { NextResponse } from "next/server";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const LOCAL_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]"]);
const NO_STORE = { "Cache-Control": "no-store, max-age=0" };
const RUN_ID_PATTERN = /^\d{8}T\d{6}Z-[a-f0-9]{12}$/;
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

function runsDirectory(): string {
  const configured = process.env.ATLAS_RUNS_DIR;
  return configured
    ? isAbsolute(configured)
      ? configured
      : resolve(process.cwd(), configured)
    : resolve(process.cwd(), "../../.atlas/runs");
}

export async function GET(
  _request: Request,
  context: { params: Promise<{ runId: string }> }
) {
  if (process.env.NODE_ENV !== "development") {
    return new NextResponse(null, { status: 404 });
  }

  const requestHeaders = await headers();
  const host = requestHeaders.get("host");
  const origin = requestHeaders.get("origin");
  if (
    !isLocalHost(host) ||
    (origin !== null && !isLocalHost(origin))
  ) {
    return new NextResponse(null, { status: 404 });
  }

  const { runId } = await context.params;
  if (!RUN_ID_PATTERN.test(runId)) {
    return new NextResponse(null, { status: 400, headers: NO_STORE });
  }

  const path = resolve(runsDirectory(), runId + ".json");
  try {
    const details = await lstat(path);
    if (!details.isFile() || details.size > MAX_ARTIFACT_BYTES) {
      return new NextResponse(null, { status: 404, headers: NO_STORE });
    }
    const parsed: unknown = JSON.parse(await readFile(path, "utf8"));
    if (
      typeof parsed !== "object" ||
      parsed === null ||
      !["atlas.experiment-run.v1", "atlas.portfolio-experiment-run.v1"].includes(
        String((parsed as Record<string, unknown>).schema_version)
      ) ||
      (parsed as Record<string, unknown>).run_id !== runId
    ) {
      return NextResponse.json(
        { status: "invalid_artifact", message: "The run artefact is not valid." },
        { status: 503, headers: NO_STORE }
      );
    }
    return NextResponse.json(
      { status: "available", run: parsed },
      { headers: NO_STORE }
    );
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") {
      return new NextResponse(null, { status: 404, headers: NO_STORE });
    }
    return NextResponse.json(
      { status: "unavailable", message: "The selected run could not be read." },
      { status: 503, headers: NO_STORE }
    );
  }
}
