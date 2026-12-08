import { call } from "@/lib/bff/client";
import { badRequest, isId, respond, withSession } from "@/lib/bff/route";
import {
  EXPORT_FORMAT_VALUES,
  EXPORT_LOCALE_PATTERN,
  EXPORT_THEME_VALUES,
  isOneOf,
  type ExportRequest,
  type Job,
} from "@/lib/contracts";

export const dynamic = "force-dynamic";

/**
 * Queues an export and returns the job. Rendering happens in a worker; the API refuses with
 * `review_required` if the run's review is not an approval, and the BFF does not work around that.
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
  // Opaque id, per ADR 0019: the API mints `run-<32hex>`, so a uuid-shaped check here refused
  // every real run. `isId` still validates — a malformed id never reaches the upstream call.
  if (!isId(typeof runId === "string" ? runId : undefined)) {
    return badRequest(session.correlationId);
  }
  if (!isOneOf(EXPORT_FORMAT_VALUES, format)) return badRequest(session.correlationId);

  // Refused here rather than forwarded: the API answers 422 for it anyway, because an export
  // without provenance is not a DocAgent export. Anything but an explicit `false` means on.
  if (input["include_citations"] === false) return badRequest(session.correlationId);
  const locale = input["locale"];

  // `theme` is the PDF look. A value outside the contract enum is refused rather than dropped:
  // silently rendering `classique` would hand the reader a file other than the one they chose.
  // For any other format it is not forwarded at all — the worker ignores it there, and keeping
  // it off the wire keeps the idempotency hash of a docx export independent of a stale picker.
  const theme = input["theme"];
  if (theme !== undefined && !isOneOf(EXPORT_THEME_VALUES, theme)) {
    return badRequest(session.correlationId);
  }

  const payload = {
    run_id: runId,
    format,
    include_citations: true,
    ...(typeof locale === "string" && EXPORT_LOCALE_PATTERN.test(locale) ? { locale } : {}),
    ...(format === "pdf" && theme !== undefined ? { theme } : {}),
  } as ExportRequest;

  return respond(
    await call<Job>({
      session,
      path: "/exports",
      method: "POST",
      json: payload,
      clientKey: input["idempotency_key"],
      // The API requires the key and `call` always sets it, so a bounded retry cannot queue a
      // second render of the same export.
      idempotent: true,
    }),
    session.correlationId,
  );
});
