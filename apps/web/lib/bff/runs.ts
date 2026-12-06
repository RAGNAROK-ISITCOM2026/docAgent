import "../server-only";
import type { Session } from "../session";
import type { JobPage } from "../contracts";
import { read } from "./server";

/** Opaque run id, per ADR 0019: validated for shape so it can never be shaped into a path. */
const RUN_ID = /^[A-Za-z0-9_.:-]{1,64}$/;

/** Ten is enough to step over OCR and export jobs to reach the newest agent run. */
const LOOKBACK = "10";

/**
 * The newest agent run started on a document, or `null`.
 *
 * Reads `GET /jobs?document_id=`, which the API scopes to the tenant and gates on the document
 * being readable, and orders newest first. Any failure answers `null`, which renders as "no run
 * yet": the page then offers to start one rather than guessing a run.
 */
export async function latestRunId(session: Session, documentId: string): Promise<string | null> {
  const query = new URLSearchParams({ document_id: documentId, limit: LOOKBACK });
  const jobs = await read<JobPage>(session, "/jobs", query);
  if (!jobs.ok) return null;
  for (const job of jobs.data.items) {
    if (job.kind !== "agent") continue;
    if (typeof job.run_id === "string" && RUN_ID.test(job.run_id)) return job.run_id;
  }
  return null;
}
