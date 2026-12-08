import "../server-only";
import { NextResponse } from "next/server";
import { readSession, type Session } from "../session";
import { errorBody, messageKeyFor, type SafeError } from "./errors";
import type { Result } from "./client";

const NO_STORE = { "Cache-Control": "no-store, private" } as const;

/**
 * `extra` carries route-chosen identifier fields (e.g. an allowlisted `reason_code`) beside the
 * mapped error. Never upstream prose: the caller decides each field and its allowlist.
 */
export function jsonError(error: SafeError, extra?: Readonly<Record<string, string>>): NextResponse {
  return NextResponse.json({ ...errorBody(error), ...extra }, {
    status: error.status === 0 ? 503 : error.status,
    headers: {
      ...NO_STORE,
      "X-Request-Id": error.correlationId,
      ...(error.retryAfterSeconds !== undefined
        ? { "Retry-After": String(error.retryAfterSeconds) }
        : {}),
    },
  });
}

export function jsonOk(data: unknown, status: number, correlationId: string): NextResponse {
  return NextResponse.json(data, {
    status,
    headers: { ...NO_STORE, "X-Request-Id": correlationId },
  });
}

/** Turns a BFF client result into a response. Only the mapped, payload-free error escapes. */
export function respond<T>(result: Result<T>, correlationId: string): NextResponse {
  return result.ok
    ? jsonOk(result.data, result.status, correlationId)
    : jsonError(result.error);
}

/**
 * Every route handler goes through here: identity is re-read from the request, a request
 * without trusted forwarded identity is refused (not served anonymously), and an unexpected
 * throw becomes a code — never a stack trace or an upstream body.
 */
export function withSession(
  handler: (session: Session, request: Request) => Promise<Response>,
): (request: Request) => Promise<Response> {
  return async (request: Request) => {
    const result = readSession(request.headers);
    if (result.kind === "unauthenticated") {
      return jsonError({
        code: "authorization_denied",
        messageKey: messageKeyFor("authorization_denied"),
        correlationId: result.correlationId,
        retryable: false,
        status: 401,
      });
    }
    try {
      return await handler(result.session, request);
    } catch {
      return jsonError({
        code: "internal_error",
        messageKey: messageKeyFor("internal_error"),
        correlationId: result.session.correlationId,
        retryable: true,
        status: 500,
      });
    }
  };
}

/** Same, for a dynamic segment. Segment values are validated by the handler, never trusted. */
export function withSessionAndParams<P>(
  handler: (session: Session, params: P, request: Request) => Promise<Response>,
): (request: Request, context: { params: Promise<P> }) => Promise<Response> {
  return async (request, context) => {
    const params = await context.params;
    return withSession((session, req) => handler(session, params, req))(request);
  };
}

/**
 * Every resource id is opaque and prefixed (ADR 0019): the API mints `job-<32hex>` and
 * `run-<32hex>`, and `tenant_id` already used this shape. There is deliberately no uuid check
 * any more — one existed, refused every id the API actually issues, and nothing calls it now.
 * Parse nothing out of an id; this only bounds its length and alphabet.
 *
 * It admits `.`, so `..` is a value this predicate accepts. That is not a traversal hole: a
 * validated segment is still only ever interpolated into a path that `upstreamUrl` re-checks
 * for `..` and `//` before any request leaves. Two independent refusals, as with identity.
 */
const ID = /^[A-Za-z0-9_.:-]{1,64}$/;

export function isId(value: string | undefined): value is string {
  return typeof value === "string" && ID.test(value);
}

/** Refuses with a contract error code before any upstream call is made. */
export function refuse(code: string, status: number, correlationId: string): NextResponse {
  return jsonError({
    code,
    messageKey: messageKeyFor(code),
    correlationId,
    retryable: status >= 500,
    status,
  });
}

export function badRequest(correlationId: string): NextResponse {
  return refuse("validation_failed", 400, correlationId);
}
