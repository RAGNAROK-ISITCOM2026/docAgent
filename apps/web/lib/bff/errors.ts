import { ERROR_CODE_VALUES, type ApiError } from "../contracts";

/**
 * What a surface is allowed to know about a failure: a stable code, an i18n key and the
 * correlation id. The upstream `message` is not forwarded even though the contract calls it
 * client-safe — a UI that renders an upstream string will eventually render content.
 */
export type SafeError = {
  readonly code: string;
  readonly messageKey: string;
  readonly correlationId: string;
  readonly retryable: boolean;
  readonly retryAfterSeconds?: number;
  readonly status: number;
  /**
   * The upstream's `details.reason_code`, when it sent a well-formed one: an identifier, never
   * prose. Kept on the error but NOT added to `errorBody` — a route forwards it only when it
   * names an allowlist of reasons its surface can explain (see the `/original` route).
   */
  readonly reasonCode?: string;
};

const REASON_CODE = /^[a-z][a-z0-9_]{0,63}$/;

function reasonCodeOf(body: unknown): string | undefined {
  const details = (body as { details?: unknown }).details;
  if (typeof details !== "object" || details === null) return undefined;
  const reason = (details as Record<string, unknown>)["reason_code"];
  return typeof reason === "string" && REASON_CODE.test(reason) ? reason : undefined;
}

const KNOWN_CODES = new Set<string>(ERROR_CODE_VALUES);

/** `error.<code>` keys exist in messages/*.json; an unknown code degrades to a generic key. */
export function messageKeyFor(code: string): string {
  return KNOWN_CODES.has(code) ? `error.${code}` : "error.unexpected";
}

function isApiError(value: unknown): value is ApiError {
  if (typeof value !== "object" || value === null) return false;
  const candidate = value as Record<string, unknown>;
  return typeof candidate["code"] === "string" && typeof candidate["correlation_id"] === "string";
}

export function toSafeError(status: number, body: unknown, correlationId: string): SafeError {
  if (isApiError(body)) {
    const retryAfter = (body as { retry_after_seconds?: unknown }).retry_after_seconds;
    const reasonCode = reasonCodeOf(body);
    return {
      code: body.code,
      messageKey: messageKeyFor(body.code),
      correlationId: body.correlation_id,
      retryable: Boolean((body as { retryable?: unknown }).retryable),
      ...(typeof retryAfter === "number" ? { retryAfterSeconds: retryAfter } : {}),
      ...(reasonCode === undefined ? {} : { reasonCode }),
      status,
    };
  }
  return {
    code: status === 404 ? "not_found" : "internal_error",
    messageKey: messageKeyFor(status === 404 ? "not_found" : "internal_error"),
    correlationId,
    retryable: status >= 500,
    status,
  };
}

/** The JSON body a BFF route returns on failure. Carries no payload and no upstream prose. */
export function errorBody(error: SafeError) {
  return {
    code: error.code,
    message_key: error.messageKey,
    correlation_id: error.correlationId,
    retryable: error.retryable,
    ...(error.retryAfterSeconds !== undefined
      ? { retry_after_seconds: error.retryAfterSeconds }
      : {}),
  };
}
