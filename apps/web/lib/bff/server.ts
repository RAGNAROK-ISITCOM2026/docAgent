import "../server-only";
import { headers } from "next/headers";
import { readSession, toViewer, type Session, type Viewer } from "../session";
import type { Report, ReportHistory, ReportVersion } from "../contracts";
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

/**
 * The report a reviewer or an editor works on, even while it awaits the decision.
 *
 * `GET /reports/{id}` is the deliverable and answers 409 `review_required` until a human has
 * decided; the version history is the working copy and is readable before that. A surface that
 * exists to make the decision reads the head version when the deliverable is held, otherwise the
 * reviewer could never see what they are asked to approve. Any other error is returned as is.
 */
export async function readWorkingReport(
  session: Session,
  runId: string,
): Promise<Result<Report>> {
  const path = `/reports/${encodeURIComponent(runId)}`;
  const report = await read<Report>(session, path);
  if (report.ok || report.error.code !== "review_required") return report;
  const history = await read<ReportHistory>(session, `${path}/versions`);
  if (!history.ok) return report;
  const head = await read<ReportVersion>(session, `${path}/versions/${String(history.data.head)}`);
  if (!head.ok) return report;
  return { ok: true, status: head.status, data: head.data.report };
}
