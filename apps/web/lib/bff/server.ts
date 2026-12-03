import "../server-only";
import { headers } from "next/headers";
import { readSession, toViewer, type Session, type Viewer } from "../session";
import { call, type Result } from "./client";

/**
 * Identity for a server component. A page reads it from the request like a route handler does;
 * there is no shared session object a stale value could survive in.
 */
export async function serverSession(): Promise<Session | null> {
  const result = readSession(await headers());
  return result.kind === "authenticated" ? result.session : null;
}

export async function serverViewer(): Promise<Viewer | null> {
  const session = await serverSession();
  return session === null ? null : toViewer(session);
}

/**
 * Reads a resource for a server component. A page never fetches its own /api route: that would
 * be a second hop with a second identity read for no gain.
 */
export async function read<T>(
  session: Session,
  path: string,
  query?: URLSearchParams,
): Promise<Result<T>> {
  return call<T>({ session, path, ...(query ? { query } : {}) });
}
