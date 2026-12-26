import { createNeonAuth } from "@neon/auth/next/server";

type NeonAuth = ReturnType<typeof createNeonAuth>;

let authClient: NeonAuth | null = null;

export function getNeonAuth(): NeonAuth | null {
  const baseUrl = process.env.NEON_AUTH_BASE_URL;
  const cookieSecret = process.env.NEON_AUTH_COOKIE_SECRET;

  if (!baseUrl || !cookieSecret || cookieSecret.length < 32) {
    return null;
  }

  if (!authClient) {
    authClient = createNeonAuth({
      baseUrl,
      cookies: { secret: cookieSecret }
    });
  }

  return authClient;
}
