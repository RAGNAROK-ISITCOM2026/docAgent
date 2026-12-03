import "../server-only";
import { BFF_MAX_RETRIES, BFF_TIMEOUT_MS, BFF_UPLOAD_TIMEOUT_MS, apiInternalUrl } from "../env";
import { outboundIdentity } from "./headers";
import { toSafeError, type SafeError } from "./errors";
import type { Session } from "../session";

export type Ok<T> = { readonly ok: true; readonly status: number; readonly data: T };
export type Err = { readonly ok: false; readonly error: SafeError };
export type Result<T> = Ok<T> | Err;

type Call = {
  readonly session: Session;
  readonly path: string;
  readonly method?: "GET" | "POST";
  readonly query?: URLSearchParams;
  readonly json?: unknown;
  readonly body?: BodyInit;
  readonly contentType?: string;
  readonly timeoutMs?: number;
  /** Retry is safe for a GET, and for a POST that carries an idempotency key. */
  readonly idempotent?: boolean;
};

/** The upstream path must be one this app declares. A caller-shaped path is not accepted. */
function upstreamUrl(path: string, query?: URLSearchParams): string {
  if (!path.startsWith("/") || path.includes("..") || path.includes("//")) {
    throw new Error("bff_invalid_upstream_path");
  }
  const suffix = query && [...query.keys()].length > 0 ? `?${query.toString()}` : "";
  return `${apiInternalUrl()}/api/v1${path}${suffix}`;
}

async function readJson(response: Response): Promise<unknown> {
  const type = response.headers.get("content-type") ?? "";
  if (!type.includes("json")) return null;
  try {
    return await response.json();
  } catch {
    // A malformed upstream body is an upstream failure, not something to show a user.
    return null;
  }
}

/**
 * One request to FastAPI with a hard deadline and a bounded retry. This never waits on OCR, a
 * RAG batch or a generation: those are jobs, and a job call returns as soon as it is queued.
 */
export async function call<T>(options: Call): Promise<Result<T>> {
  const method = options.method ?? "GET";
  const idempotent = options.idempotent ?? method === "GET";
  const retries = idempotent ? BFF_MAX_RETRIES : 0;
  const timeoutMs = options.timeoutMs ?? BFF_TIMEOUT_MS;
  const correlationId = options.session.correlationId;

  let url: string;
  try {
    url = upstreamUrl(options.path, options.query);
  } catch {
    return { ok: false, error: toSafeError(500, null, correlationId) };
  }

  const headers = outboundIdentity(options.session);
  let body: BodyInit | undefined;
  if (options.json !== undefined) {
    headers.set("Content-Type", "application/json");
    body = JSON.stringify(options.json);
  } else if (options.body !== undefined) {
    if (options.contentType) headers.set("Content-Type", options.contentType);
    body = options.body;
  }

  let lastStatus = 503;
  for (let attempt = 0; attempt <= retries; attempt += 1) {
    try {
      const response = await fetch(url, {
        method,
        headers,
        ...(body !== undefined ? { body } : {}),
        cache: "no-store",
        redirect: "error",
        signal: AbortSignal.timeout(timeoutMs),
      });

      if (response.ok) {
        return { ok: true, status: response.status, data: (await readJson(response)) as T };
      }

      lastStatus = response.status;
      // 4xx is an answer, not a failure to retry. Only a server-side blip is worth another try.
      if (response.status < 500 || attempt === retries) {
        return {
          ok: false,
          error: toSafeError(response.status, await readJson(response), correlationId),
        };
      }
    } catch {
      // Network and timeout detail stays here; it would name an internal host.
      if (attempt === retries) {
        return { ok: false, error: toSafeError(503, null, correlationId) };
      }
    }
    await new Promise((resolve) => setTimeout(resolve, 150 * 2 ** attempt));
  }

  return { ok: false, error: toSafeError(lastStatus, null, correlationId) };
}

export function upload<T>(options: Omit<Call, "method" | "timeoutMs">): Promise<Result<T>> {
  return call<T>({ ...options, method: "POST", timeoutMs: BFF_UPLOAD_TIMEOUT_MS });
}

/**
 * Opens the upstream AG-UI stream and hands the body back untouched. The route handler returns
 * immediately with a streaming response: the handler holds no buffer and does no work per event.
 */
export async function openEventStream(
  session: Session,
  path: string,
  signal: AbortSignal,
): Promise<{ ok: true; body: ReadableStream<Uint8Array> } | Err> {
  const headers = outboundIdentity(session);
  headers.set("Accept", "text/event-stream");
  try {
    const response = await fetch(upstreamUrl(path), {
      method: "GET",
      headers,
      cache: "no-store",
      redirect: "error",
      signal,
    });
    if (!response.ok || response.body === null) {
      return {
        ok: false,
        error: toSafeError(response.status, await readJson(response), session.correlationId),
      };
    }
    return { ok: true, body: response.body };
  } catch {
    return { ok: false, error: toSafeError(503, null, session.correlationId) };
  }
}
