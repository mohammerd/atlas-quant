import { getNeonAuth } from "@/lib/auth/server";

const handlers = getNeonAuth()?.handler();

async function authNotConfigured() {
  return Response.json(
    { status: "not_ready", dependency: "authentication" },
    { status: 503 }
  );
}

export const GET = handlers?.GET ?? authNotConfigured;
export const POST = handlers?.POST ?? authNotConfigured;
export const PUT = handlers?.PUT ?? authNotConfigured;
export const PATCH = handlers?.PATCH ?? authNotConfigured;
export const DELETE = handlers?.DELETE ?? authNotConfigured;
