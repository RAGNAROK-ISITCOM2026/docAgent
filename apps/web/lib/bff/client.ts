import "../server-only";
import { BFF_MAX_RETRIES, BFF_TIMEOUT_MS, BFF_UPLOAD_TIMEOUT_MS, apiInternalUrl } from "../env";
import { outboundIdentity, writeIdempotencyKey } from "./headers";
import { toSafeError, type SafeError } from "./errors";
import type { Session } from "../session";

export type Ok<T> = { readonly ok: true; readonly status: number; readonly data: T };
export type Err = { readonly ok: false; readonly error: SafeError };
export type Result<T> = Ok<T> | Err;

type Call = {
  readonly session: Session;
  readonly path: string;
  /**
   * `PUT` and `DELETE` exist for the admin routes only. The contract is explicit that they need
   * no `Idempotency-Key` — the caller names the resource, so the outcome is the same however
   * many times the request arrives — which is why the header below stays `POST`-only.
   */
  readonly method?: "GET" | "POST" | "PUT" | "DELETE";
  readonly query?: URLSearchParams;
  readonly json?: unknown;
  readonly body?: BodyInit;
  readonly contentType?: string;
  readonly timeoutMs?: number;
  /**
   * Retry is safe for a GET, and for a POST that carries an idempotency key. It is NOT assumed
   * for `PUT`/`DELETE`: a provider activation writes an audit row naming who confirmed and
   * when, so a replayed write is a second entry in that journal. Idempotent *in effect* is not
   * the same as safe to replay, so the default stays closed and a caller has to opt in.
   */
  readonly idempotent?: boolean;
  /**
   * Surface-supplied idempotency key. Not forwarded as given: it is one input to the header
   * derived in `writeIdempotencyKey`. Omit it and the key is derived from the body instead.
   */
  readonly clientKey?: unknown;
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

  // Set here rather than in each handler so a write route cannot forget it — the API refuses
  // `POST /jobs`, `POST /exports` and `POST /privacy/rights-requests` outright without it.
  //
  // Only when there is deterministic material: a multipart upload has no canonical form this
  // layer could hash without buffering the file, which it must not do. Deriving from the route
  // alone would give every upload by one user the same key, so the second would replay the
  // first. The upload endpoint is not key-gated upstream; if it ever becomes so, it has to pass
  // a `clientKey` rather than inherit a constant.
  if (method === "POST" && (options.json !== undefined || options.clientKey !== undefined)) {
    headers.set(
      "Idempotency-Key",
      writeIdempotencyKey({
        session: options.session,
        route: `${method} ${options.path}`,
        payload: options.json,
        clientKey: options.clientKey,
      }),
    );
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
/**
 * Opens a rendered export artefact and hands the body back untouched.
 *
 * The body is never read here: a PDF or a DOCX is document content, and buffering one into the
 * route handler would both hold the whole file in the web process and put document bytes
 * somewhere this app has no business keeping them. The caller gets the stream and the upstream's
 * own `Content-Type`, which it must validate against its own allowlist before echoing — this
 * function deliberately does not decide what media types are acceptable, because that is a
 * response-header decision and belongs with the handler that writes the headers.
 *
 * `status` is returned on the success path too, so the handler can tell 200 from a 409 the API
 * uses for "still rendering" without guessing from an empty body.
 */
export async function openArtifact(
  session: Session,
  path: string,
  accept: readonly string[],
  signal?: AbortSignal,
): Promise<
  | { ok: true; status: number; contentType: string | null; body: ReadableStream<Uint8Array> }
  | Err
> {
  const headers = outboundIdentity(session);
  headers.set("Accept", accept.join(", "));
  try {
    const response = await fetch(upstreamUrl(path), {
      method: "GET",
      headers,
      cache: "no-store",
      redirect: "error",
      ...(signal ? { signal } : {}),
    });
    if (!response.ok || response.body === null) {
      return {
        ok: false,
        error: toSafeError(response.status, await readJson(response), session.correlationId),
      };
    }
    return {
      ok: true,
      status: response.status,
      contentType: response.headers.get("content-type"),
      body: response.body,
    };
  } catch {
    return { ok: false, error: toSafeError(503, null, session.correlationId) };
  }
}

export async function openEventStream(
  session: Session,
  path: string,
  signal: AbortSignal,
  query?: URLSearchParams,
): Promise<{ ok: true; body: ReadableStream<Uint8Array> } | Err> {
  const headers = outboundIdentity(session);
  headers.set("Accept", "text/event-stream");
  try {
    const response = await fetch(upstreamUrl(path, query), {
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


