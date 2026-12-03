/** The single import point for everything that comes from `packages/contracts`.
 *
 *  Two halves, one file, so there is exactly one place to fix when generation lands:
 *
 *  1. TYPES are re-exported from the generated output. They are NOT redefined here.
 *     `packages/contracts/generated/ts/` is still empty — the generators are not installed and
 *     `scripts/contracts-generate.sh` exits 2 naming them — so these imports do not resolve
 *     yet. They are left pointing at the real producer rather than replaced by hand-written
 *     shapes, which is the rule. `import type` is erased at runtime, so the enums below work
 *     regardless.
 *
 *  2. ENUM VALUES, which the BFF needs at runtime to validate a request before forwarding it.
 *     A type cannot do that: `exhaustive` erases. These tuples mirror the contract and
 *     `tests/contracts-drift.test.ts` reads `openapi/api-v1.yaml` and `schemas/common/error.json`
 *     off disk and fails if any of them drifts, so they cannot quietly diverge.
 */
import type { components } from "@docagent/contracts/api-v1";

type Schemas = components["schemas"];

// ---------------------------------------------------------------------------- types
export type Sensitivity = Schemas["Sensitivity"];
export type DocumentState = Schemas["DocumentState"];
export type DocumentAccepted = Schemas["DocumentAccepted"];
export type Document = Schemas["Document"];
export type DocumentVersion = Schemas["DocumentVersion"];
export type DocumentPage = Schemas["DocumentPage"];

export type JobRequest = Schemas["JobRequest"];
export type Job = Schemas["Job"];
export type JobPage = Schemas["JobPage"];

export type Run = Schemas["Run"];
export type ReviewDecision = Schemas["ReviewDecision"];

export type Provenance = Schemas["Provenance"];
export type SectionStatus = Schemas["SectionStatus"];
export type ReportSection = Schemas["ReportSection"];
export type Report = Schemas["Report"];

export type ExportRequest = Schemas["ExportRequest"];

export type RightsRequest = Schemas["RightsRequest"];
export type StoreErasureState = Schemas["StoreErasureState"];
export type RightsRequestState = Schemas["RightsRequestState"];

export type AguiEvent = Schemas["AguiEvent"];

// `Error` is a global; the contract envelope gets an unambiguous name.
export type ApiError = Schemas["Error"];

// ------------------------------------------------------------------- enum values
export const SENSITIVITY_VALUES = ["public", "internal", "confidential", "sensitive"] as const;

export const DOCUMENT_STATE_VALUES = [
  "quarantined",
  "scanning",
  "accepted",
  "extracting",
  "ready",
  "needs_review",
  "rejected",
  "erased",
] as const;

export const JOB_KIND_VALUES = ["ocr", "agent", "export", "privacy"] as const;

export const JOB_STATE_VALUES = [
  "queued",
  "running",
  "succeeded",
  "failed",
  "cancelled",
  "dead_lettered",
] as const;

export const RUN_STATE_VALUES = [
  "accepted",
  "planning",
  "running",
  "awaiting_review",
  "completed",
  "failed",
  "cancelled",
] as const;

export const REVIEW_DECISION_VALUES = ["approve", "reject", "request_changes"] as const;

export const SECTION_STATUS_VALUES = ["supported", "partial", "unsupported"] as const;

export const EXPORT_FORMAT_VALUES = ["pdf", "docx", "json", "csv"] as const;

export const RIGHTS_KIND_VALUES = [
  "access",
  "rectification",
  "erasure",
  "restriction",
  "portability",
  "objection",
] as const;

export const RIGHTS_SCOPE_VALUES = ["document", "subject", "corpus"] as const;

export const RIGHTS_STATE_VALUES = ["open", "in_progress", "completed", "failed"] as const;

export const STORE_ACTION_VALUES = [
  "delete",
  "anonymise",
  "pseudonymise",
  "replay-on-restore",
  "not-applicable",
] as const;

export const STORE_STATE_VALUES = ["pending", "done", "failed", "unverifiable"] as const;

export const AGUI_EVENT_VALUES = [
  "run_accepted",
  "plan_validated",
  "step_started",
  "step_progress",
  "step_finished",
  "step_failed",
  "approval_required",
  "run_completed",
  "run_cancelled",
] as const;

/** schemas/common/error.json. Mirrors docagent_shared.errors: one failure, one name. */
export const ERROR_CODE_VALUES = [
  "authorization_denied",
  "tenant_isolation_violation",
  "corpus_blocked",
  "retrieval_budget_exceeded",
  "no_evidence",
  "structure_selection_failed",
  "render_failed",
  "field_invariant_violated",
  "chunking_failed",
  "embedding_failed",
  "embedding_budget_exceeded",
  "quota_exceeded",
  "back_pressure_active",
  "document_quarantined",
  "antivirus_unavailable",
  "unsupported_media_type",
  "payload_too_large",
  "page_limit_exceeded",
  "duration_limit_exceeded",
  "provider_not_activated",
  "provider_unavailable",
  "provider_budget_exceeded",
  "endpoint_refused",
  "validation_failed",
  "not_found",
  "conflict",
  "review_required",
  "erasure_incomplete",
  "internal_error",
] as const;

// --------------------------------------------------------------- contract patterns
/** ReviewDecision.reason_key. No underscore: a key with one is refused by the API. */
export const REASON_KEY_PATTERN = /^[a-z0-9.]+$/;
/** ExportRequest.locale. */
export const EXPORT_LOCALE_PATTERN = /^[a-z]{2}(-[A-Z]{2})?$/;
/** Document.content_hash and Provenance.source_hash. */
export const CONTENT_HASH_PATTERN = /^sha256:[0-9a-f]{64}$/;

/** Narrows an unknown to one of a contract enum's values. */
export function isOneOf<T extends string>(
  values: readonly T[],
  candidate: unknown,
): candidate is T {
  return typeof candidate === "string" && (values as readonly string[]).includes(candidate);
}
