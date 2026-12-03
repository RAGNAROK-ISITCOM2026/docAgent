import { NextResponse } from "next/server";
import { readSession, toViewer } from "@/lib/session";

export const dynamic = "force-dynamic";

/**
 * The minimal viewer the browser is allowed to know: role names and affordance flags. No user
 * id, no email hash, no group string, no tenant id. These flags decide what a button looks
 * like; the API decides what happens.
 */
export async function GET(request: Request): Promise<Response> {
  const result = readSession(request.headers);
  if (result.kind === "unauthenticated") {
    return NextResponse.json(
      { authenticated: false },
      { status: 401, headers: { "Cache-Control": "no-store, private" } },
    );
  }
  return NextResponse.json(
    { authenticated: true, viewer: toViewer(result.session) },
    { status: 200, headers: { "Cache-Control": "no-store, private" } },
  );
}
