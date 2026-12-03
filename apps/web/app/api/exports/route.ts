import { call } from "@/lib/bff/client";
import { badRequest, respond, withSession } from "@/lib/bff/route";
import {
  EXPORT_FORMAT_VALUES,
  EXPORT_LOCALE_PATTERN,
  isOneOf,
  type ExportRequest,
  type Job,
} from "@/lib/contracts";

export const dynamic = "force-dynamic";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/**
 * Queues an export and returns the job. Rendering happens in a worker; the API refuses with
 * `conflict` if the result has not been reviewed, and the BFF does not work around that.
 */
export const POST = withSession(async (session, request) => {
  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return badRequest(session.correlationId);
  }
  if (typeof body !== "object" || body === null) return badRequest(session.correlationId);
  const input = body as Record<string, unknown>;

  const runId = input["run_id"];
  const format = input["format"];
  if (typeof runId !== "string" || !UUID.test(runId)) return badRequest(session.correlationId);
  if (!isOneOf(EXPORT_FORMAT_VALUES, format)) return badRequest(session.correlationId);

  const includeCitations = input["include_citations"];
  const locale = input["locale"];

  const payload = {
    run_id: runId,
    format,
    // Citations are the default and stay on unless the caller explicitly opted out.
    include_citations: includeCitations === false ? false : true,
    ...(typeof locale === "string" && EXPORT_LOCALE_PATTERN.test(locale) ? { locale } : {}),
  } as ExportRequest;

  return respond(
    await call<Job>({ session, path: "/exports", method: "POST", json: payload }),
    session.correlationId,
  );
});
