import { lstat, readFile } from "node:fs/promises";
import { isAbsolute, resolve } from "node:path";
import { headers } from "next/headers";
import { NextResponse } from "next/server";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const LOCAL_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]"]);
const NO_STORE = { "Cache-Control": "no-store, max-age=0" };
const MAX_SNAPSHOT_BYTES = 2 * 1024 * 1024;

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
  return isLocalHost(host) && (origin === null || isLocalHost(origin));
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isDecimalString(value: unknown): value is string {
  return typeof value === "string" && /^-?\d+(\.\d+)?([eE][+-]?\d+)?$/.test(value);
}

function isPaperSnapshot(value: unknown): value is Record<string, unknown> {
  if (!isRecord(value)) return false;
  const snapshot = value.snapshot;
  const cash = value.cash_balances;
  const positions = value.positions;
  const orders = value.orders;

  if (
    value.schema_version !== "atlas.paper-dashboard.v1" ||
    value.paper_only !== true ||
    value.execution_enabled !== false ||
    typeof value.account_id !== "string" ||
    !value.account_id.trim() ||
    typeof value.base_currency !== "string" ||
    typeof value.generated_at !== "string" ||
    Number.isNaN(Date.parse(value.generated_at)) ||
    typeof value.audit_chain_valid !== "boolean" ||
    !isRecord(snapshot) ||
    typeof snapshot.captured_at !== "string" ||
    Number.isNaN(Date.parse(snapshot.captured_at)) ||
    !isDecimalString(snapshot.equity) ||
    !isDecimalString(snapshot.gross_exposure) ||
    !isDecimalString(snapshot.realized_pnl) ||
    !isDecimalString(snapshot.unrealized_pnl) ||
    !Array.isArray(cash) ||
    cash.length > 100 ||
    !Array.isArray(positions) ||
    positions.length > 1000 ||
    !Array.isArray(orders) ||
    orders.length > 100 ||
    typeof value.fill_count !== "number" ||
    !Number.isInteger(value.fill_count) ||
    value.fill_count < 0 ||
    typeof value.notice !== "string"
  ) {
    return false;
  }

  for (const balance of cash) {
    if (
      !isRecord(balance) ||
      typeof balance.currency !== "string" ||
      !isDecimalString(balance.settled) ||
      !isDecimalString(balance.reserved) ||
      !isDecimalString(balance.available)
    ) return false;
  }

  for (const position of positions) {
    if (
      !isRecord(position) ||
      typeof position.instrument_id !== "string" ||
      typeof position.asset_class !== "string" ||
      !isDecimalString(position.quantity) ||
      !isDecimalString(position.average_entry_price) ||
      !isDecimalString(position.mark_price) ||
      !isDecimalString(position.market_value) ||
      !isDecimalString(position.unrealized_pnl) ||
      typeof position.quote_currency !== "string" ||
      typeof position.marked_at !== "string" ||
      Number.isNaN(Date.parse(position.marked_at))
    ) return false;
  }

  for (const order of orders) {
    if (
      !isRecord(order) ||
      typeof order.order_id !== "string" ||
      typeof order.intent_id !== "string" ||
      typeof order.instrument_id !== "string" ||
      typeof order.asset_class !== "string" ||
      typeof order.side !== "string" ||
      typeof order.status !== "string" ||
      !isDecimalString(order.quantity) ||
      !isDecimalString(order.filled_quantity) ||
      typeof order.quote_currency !== "string" ||
      typeof order.strategy_id !== "string" ||
      typeof order.strategy_version !== "string" ||
      typeof order.updated_at !== "string" ||
      Number.isNaN(Date.parse(order.updated_at)) ||
      typeof order.risk_outcome !== "string" ||
      !Array.isArray(order.risk_rejection_codes) ||
      order.risk_rejection_codes.some((code) => typeof code !== "string") ||
      typeof order.shariah_review_status !== "string" ||
      !(order.shariah_passed === null || typeof order.shariah_passed === "boolean") ||
      !(order.pretrade_allowed === null || typeof order.pretrade_allowed === "boolean")
    ) return false;
  }

  return true;
}

function snapshotPath(): string {
  const configured = process.env.ATLAS_PAPER_DASHBOARD_PATH;
  if (!configured) return resolve(process.cwd(), "../../.atlas/paper-dashboard.json");
  return isAbsolute(configured) ? configured : resolve(process.cwd(), configured);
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
    const path = snapshotPath();
    const details = await lstat(path);
    if (!details.isFile() || details.isSymbolicLink() || details.size > MAX_SNAPSHOT_BYTES) {
      return NextResponse.json(
        { status: "invalid_snapshot", message: "The paper dashboard snapshot is not a regular, bounded file." },
        { status: 503, headers: NO_STORE }
      );
    }

    const parsed: unknown = JSON.parse(await readFile(path, "utf8"));
    if (!isPaperSnapshot(parsed)) {
      return NextResponse.json(
        { status: "invalid_snapshot", message: "The paper dashboard snapshot has an unsupported structure." },
        { status: 503, headers: NO_STORE }
      );
    }

    return NextResponse.json(
      { status: "available", dashboard: parsed },
      { headers: NO_STORE }
    );
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") {
      return NextResponse.json(
        {
          status: "not_generated",
          message: "Export the local paper dashboard snapshot with the Atlas CLI."
        },
        { headers: NO_STORE }
      );
    }

    return NextResponse.json(
      { status: "unavailable", message: "The local paper account snapshot could not be read." },
      { status: 503, headers: NO_STORE }
    );
  }
}
