import "./server-only";

// Read at call time, not at module load: the image is built without any value, and a missing
// variable must fail the request, not the build.
function read(name: string): string | undefined {
  const value = process.env[name];
  return value && value.length > 0 ? value : undefined;
}

export class ConfigError extends Error {
  readonly variable: string;

  // A plain field, not a parameter property: the latter is TypeScript syntax carrying runtime
  // semantics, which puts the module out of reach of a type-stripping test runner.
  constructor(variable: string) {
    // The variable NAME is safe to carry; a value never is.
    super(`missing_configuration:${variable}`);
    this.variable = variable;
  }
}

function required(name: string): string {
  const value = read(name);
  if (!value) throw new ConfigError(name);
  return value;
}

/** Base URL of the FastAPI service on the internal network. Server-side only. */
export function apiInternalUrl(): string {
  const raw = required("API_INTERNAL_URL");
  const url = new URL(raw);
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new ConfigError("API_INTERNAL_URL");
  }
  return url.toString().replace(/\/+$/, "");
}

/** CIDRs allowed to assert forwarded identity. Empty means: trust nothing. */
export function trustedProxyCidrs(): readonly string[] {
  return (read("TRUSTED_PROXY_CIDRS") ?? "")
    .split(",")
    .map((entry) => entry.trim())
    .filter((entry) => entry.length > 0);
}

/** Mirrors TENANT_MAX_UPLOAD_BYTES so the UI refuses before the proxy does. */
export function maxUploadBytes(): number {
  const parsed = Number.parseInt(read("TENANT_MAX_UPLOAD_BYTES") ?? "", 10);
  // Fail closed on an unreadable quota: a small ceiling, never an unlimited one.
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 5 * 1024 * 1024;
}

/**
 * The corpus an upload is filed into. The UI deliberately does not ask: a corpus is an
 * authorization scope, and letting a depositor type one lets a typo file a document outside the
 * scope its ACL was written for. One corpus per tenant is the launch shape; choosing among
 * several belongs to an admin surface, never to the upload form.
 */
export function defaultCorpusId(): string {
  const configured = (read("DOCAGENT_DEFAULT_CORPUS_ID") ?? "").trim();
  // Fail closed on an unreadable value: one known scope, never a guess derived from input.
  return /^[A-Za-z0-9_.:-]{1,64}$/.test(configured) ? configured : "default";
}

/**
 * The art. 6 basis the deposit quotes, from configuration — never from the upload form.
 *
 * Same reasoning as `defaultCorpusId` above, and the stronger half of it: the corpus decides
 * which ACL scope a document lands in, and the basis decides whether it may be processed at
 * all. `privacy/legal_basis.py:CorpusDocumentTypePort` puts it plainly - "a GDPR control must
 * not take its input from the party it constrains" - so a client-submitted basis reference is
 * ignored here exactly as a client-submitted `corpus_id` is.
 *
 * Returns "" when unset or malformed, and the upload route then sends no reference at all. That
 * is deliberate: `resolve_basis` treats an absent reference as `no_legal_basis` and keeps the
 * document in quarantine. An unconfigured deployment refuses; it does not guess a basis.
 *
 * Choosing among several registered bases belongs to an admin surface, like choosing a corpus.
 */
export function defaultLegalBasisRef(): string {
  const configured = (read("DOCAGENT_DEFAULT_LEGAL_BASIS_REF") ?? "").trim();
  // Same shape as `legal_basis_ref_shape` in migration 0016.
  return /^[A-Za-z0-9_-]{1,64}$/.test(configured) ? configured : "";
}

export function isProduction(): boolean {
  return (read("APP_ENV") ?? read("NODE_ENV")) === "production";
}

export function isDevelopment(
  nodeEnvironment = read("NODE_ENV"),
  appEnvironment = read("APP_ENV"),
): boolean {
  return (
    nodeEnvironment === "development" &&
    (appEnvironment === undefined || appEnvironment === "development")
  );
}

/**
 * Whether the dev-only CSP relaxation may be emitted. `middleware.ts` asks here instead of
 * reading `process.env` itself, so the environment is still read in exactly one module — the
 * invariant `tests/boundaries.test.ts` gates, and the reason a value that happens to be a
 * secret cannot be picked up somewhere that later ends up in a client bundle.
 *
 * Fail closed, and deliberately not `!isProduction()`: a production signal from EITHER variable
 * keeps the strict header. `isProduction()` prefers `APP_ENV`, so `APP_ENV=development` with
 * `NODE_ENV=production` would have relaxed the CSP of a production build.
 */
export function allowDevCspRelaxation(): boolean {
  return read("NODE_ENV") !== "production" && read("APP_ENV") !== "production";
}

export const BFF_TIMEOUT_MS = 10_000;
export const BFF_UPLOAD_TIMEOUT_MS = 60_000;
/** A job is created and we return. Nothing here ever waits on OCR or a generation. */
export const BFF_MAX_RETRIES = 2;

/** Public edge URL for WebSocket connections (browser -> edge). */
export function getEdgeUrl(): string {
  const raw = read("EDGE_PUBLIC_URL") ?? (isDevelopment() ? "http://localhost:8080" : "");
  if (!raw) throw new ConfigError("EDGE_PUBLIC_URL");
  const url = new URL(raw);
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new ConfigError("EDGE_PUBLIC_URL");
  }
  return url.toString().replace(/\/+$/, "");
}
