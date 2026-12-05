import { openEventStream } from "@/lib/bff/client";
import { badRequest, isId, jsonError, withSessionAndParams } from "@/lib/bff/route";

export const dynamic = "force-dynamic";
// Node runtime: the stream is piped through, so the handler must not be buffered by the edge.
export const runtime = "nodejs";
export const fetchCache = "force-no-store";

/**
 * Proxies the AG-UI stream. The handler forwards bytes and holds nothing: no accumulation, no
 * per-event work, no job execution. The frames carry identifiers, state and progress only, so
 * the pass-through cannot leak document content.
 */
export const GET = withSessionAndParams<{ runId: string }>(async (session, params, request) => {
  // Opaque id, per ADR 0019: the API mints `job-`/`run-`-prefixed ids, which the uuid
  // shape refused. `isId` still validates, so a malformed id never reaches upstream.
  if (!isId(params.runId)) return badRequest(session.correlationId);

  const url = new URL(request.url);
  const cursors = url.searchParams.getAll("last_sequence");
  if (cursors.length > 1) return badRequest(session.correlationId);
  let query: URLSearchParams | undefined;
  if (cursors.length === 1) {
    const raw = cursors[0];
    if (raw === undefined || !/^\d+$/.test(raw)) return badRequest(session.correlationId);
    const cursor = Number(raw);
    if (!Number.isSafeInteger(cursor)) return badRequest(session.correlationId);
    query = new URLSearchParams({ last_sequence: String(cursor) });
  }

  // A client that navigates away must close the upstream connection, not leave it open on the
  // API for the length of the run.
  const controller = new AbortController();
  request.signal.addEventListener("abort", () => controller.abort(), { once: true });

  const stream = await openEventStream(
    session,
    `/runs/${params.runId}/events`,
    controller.signal,
    query,
  );
  if (!stream.ok) return jsonError(stream.error);

  return new Response(stream.body, {
    status: 200,
    headers: {
      "Content-Type": "text/event-stream; charset=utf-8",
      "Cache-Control": "no-store, private, no-transform",
      Connection: "keep-alive",
      // Defeats proxy buffering, which would turn a progress stream into one late burst.
      "X-Accel-Buffering": "no",
      "X-Request-Id": session.correlationId,
    },
  });
});
