import { NextResponse, type NextRequest } from "next/server";
import { getNeonAuth } from "@/lib/auth/server";

const auth = getNeonAuth();

function authNotConfigured(_request: NextRequest) {
  // CI browser tests run without Neon credentials. Keep the bypass explicitly
  // scoped to the local Playwright server; deployed environments remain fail-closed.
  if (process.env.ATLAS_E2E_TEST_MODE === "1") {
    return NextResponse.next();
  }

  return NextResponse.json(
    { status: "not_ready", dependency: "authentication" },
    { status: 503 }
  );
}

export default auth?.middleware({
  loginUrl: "/auth/sign-in",
  publicRoutes: ["/auth/sign-in", "/auth/sign-up", "/auth/verify-email"]
}) ?? authNotConfigured;

export const config = {
  matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"]
};
