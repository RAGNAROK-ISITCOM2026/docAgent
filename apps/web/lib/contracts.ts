/** The single import point for everything that comes from `packages/contracts`.
 *
 *  Two halves, one file, so there is exactly one place to fix when a schema moves:
 *
 *  1. TYPES are re-exported from the generated output. They are NOT redefined here.
 *     `packages/contracts/generated/ts/` is populated and every one of these imports resolves
 *     under `tsc`; `scripts/contracts-generate.sh --check` is the gate that keeps it that way.
 *     `import type` is erased at runtime, so the enums below stand on their own regardless.
 *
 *  2. ENUM VALUES, which the BFF needs at runtime to validate a request before forwarding it.
 *     A type cannot do that: `exhaustive` erases. These tuples mirror the contract and
 *     `tests/contracts-drift.test.ts` reads the OpenAPI document and referenced JSON schemas off
 *     disk and fails if any of them drifts, so they cannot quietly diverge.
 */
import type { components } from "@docagent/contracts/api-v1";

type Schemas = components["schemas"];

// ---------------------------------------------------------------------------- types
export type Sensitivity = Schemas["Sensitivity"];
export type DocumentState = Schemas["DocumentState"];
export type DocumentAccepted = Schemas["DocumentAccepted"];
export type Document = Schemas["Document"];
export type DocumentVersion = Schemas["DocumentVersion"];
// Extracted document content. UNTRUSTED: render only through `DocumentText`, which runs
// `asDisplayText` and isolates direction. Never interpolate it into markup or a prompt.
export type DocumentTextPayload = Schemas["DocumentText"];
export type DocumentTextPage = Schemas["DocumentTextPage"];
// The analysis envelope `GET /documents/{id}/analysis` returns: the API plane's shape,
// not the agent's raw AnalyzerOutput. `claims[].statement` is document-derived and
// UNTRUSTED — render it through DocumentText, never as markup.
export type Analysis = Schemas["Analysis"];
export type AnalysisClaim = Schemas["Claim"];
export type AnalysisCoverage = Schemas["AnalysisCoverage"];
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

// The report editor (api-v1.yaml 1.4.0). A patch carries decisions and catalogue keys only:
// there is no text field, so the editor cannot submit prose or a citation.
export type BlockDecision = Schemas["BlockDecision"];
export type BlockPatch = Schemas["BlockPatch"];
export type BlockDecisionState = Schemas["BlockDecisionState"];
export type ReportPatchRequest = Schemas["ReportPatchRequest"];
export type ReportRestoreRequest = Schemas["ReportRestoreRequest"];
export type ReportVersion = Schemas["ReportVersion"];
export type ReportVersionOrigin = Schemas["ReportVersionOrigin"];
export type ReportVersionSummary = Schemas["ReportVersionSummary"];
export type ReportHistory = Schemas["ReportHistory"];

// `GET /runs/{run_id}/findings`. `items` is document-derived in part (`summary`): UNTRUSTED.
export type FindingPage = Schemas["FindingPage"];
export type FindingCounts = Schemas["FindingCounts"];

export type ExportRequest = Schemas["ExportRequest"];
export type ExportTheme = Schemas["ExportTheme"];

// The conversational assistant (api-v1.yaml 1.7.0). `reply.text` is model output: UNTRUSTED,
// rendered as text only. `reply.action` is a proposal the user confirms; it grants nothing.
export type AssistantMessageRequest = Schemas["AssistantMessageRequest"];
export type AssistantMessage = Schemas["AssistantMessage"];
export type AssistantMessageState = Schemas["AssistantMessageState"];
export type AssistantReply = Schemas["AssistantReply"];
export type AssistantAction = Schemas["AssistantAction"];
// Hyphenated because the generator names it after the schema file, not after the title.
export type ExportManifest = Schemas["export-manifest"];

/**
 * `export_id` is the id of the job `POST /exports` returned — one accepted request is one export,
 * and a repeat is a new version with its own manifest rather than an overwrite.
 *
 * The media type per format is fixed here rather than taken from the upstream response, because
 * the BFF echoes a `Content-Type` to a browser: an upstream value forwarded unchecked is a
 * response header chosen by something other than this app. `csv` is `text/csv` and not
 * `text/html` by construction, which is the half of the rule that matters.
 */
export const EXPORT_MEDIA_TYPES = {
  pdf: "application/pdf",
  docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  json: "application/json",
  csv: "text/csv",
} as const;

export type RightsRequest = Schemas["RightsRequest"];
export type StoreErasureState = Schemas["StoreErasureState"];
export type RightsRequestState = Schemas["RightsRequestState"];

export type AguiEvent = Schemas["AguiEvent"];

// Admin & Integrations. `/admin/models` is read-only; the two write paths are `PUT`/`DELETE`,
// which the contract says need no `Idempotency-Key` because the caller names the resource.
export type ProviderMode = Schemas["ProviderMode"];
export type Activation = Schemas["Activation"];
export type ModelEntry = Schemas["ModelEntry"];
export type Governance = Schemas["Governance"];
export type CorpusMapping = Schemas["CorpusMapping"];
export type CorpusMappingPage = Schemas["CorpusMappingPage"];
export type CorpusMappingRequest = Schemas["CorpusMappingRequest"];

// `Error` is a global; the contract envelope gets an unambiguous name.
export type ApiError = Schemas["Error"];

/**
 * Audit Center and Analysis Center.
 *
 * These four come from the **standalone JSON Schemas**, not from the OpenAPI document, through
 * the `./schemas/*` export `packages/contracts` publishes. `openapi/api-v1.yaml` does not yet
 * declare `GET /runs/{run_id}/findings` or `GET /documents/{document_id}/analysis` (I1 is
 * building both), but `schemas/finding.json`, `agents/auditor.out.json` and
 * `agents/analyzer.out.json` are real, generated, and are the shape those routes will serve.
 *
 * So the two surfaces are type-safe against a contract rather than against a shape invented
 * here, which is the rule. The day the paths are declared these move to indexed accesses into
 * `Schemas` and nothing else in the app changes.
 */
export type { Finding } from "@docagent/contracts/schemas/finding";
export type { AuditorOutput } from "@docagent/contracts/schemas/agents/auditor.out";
export type { AnalyzerOutput, Claim } from "@docagent/contracts/schemas/agents/analyzer.out";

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

/**
 * What `POST /jobs` may be ASKED for, which is not what a Job may BE.
 *
 * `JOB_KIND_VALUES` above is `Job.kind` — jobs of all four kinds exist and are reported, so it
 * is correctly wide. Validating the request body against it let `kind: "ocr"` through the BFF
 * to an API that answers 422, surfacing as "Données invalides." with no way for the user to
 * know the route never accepted it. `JobRequest.kind` in the contract is `[agent]`.
 */
export const JOB_REQUEST_KIND_VALUES = ["agent"] as const;

export const JOB_STATE_VALUES = [
  "queued",
  "held",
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

export const BLOCK_DECISION_VALUES = ["pending", "accepted", "rejected"] as const;

export const REPORT_VERSION_ORIGIN_VALUES = ["generated", "patched", "restored"] as const;

export const EXPORT_FORMAT_VALUES = ["pdf", "docx", "json", "csv"] as const;

/** `ExportRequest.theme`: the PDF look. The worker ignores it for docx, json and csv. */
export const EXPORT_THEME_VALUES = ["classique", "moderne", "rapport", "original"] as const;
/** The contract's `default`, so a request that names no theme renders the same either way. */
export const DEFAULT_EXPORT_THEME: ExportTheme = "classique";

/** `AssistantMessageState`. The last three are terminal: polling stops on them. */
export const ASSISTANT_MESSAGE_STATE_VALUES = [
  "queued",
  "running",
  "answered",
  "failed",
  "unavailable",
] as const;

/** `AssistantMessageRequest.locale`. */
export const ASSISTANT_LOCALE_VALUES = ["fr", "ar", "en"] as const;

/** `AssistantAction.kind`. Four proposals; none of them approves, rejects or configures. */
export const ASSISTANT_ACTION_KIND_VALUES = [
  "start_analysis",
  "open_review",
  "export",
  "navigate",
] as const;

/** `AssistantAction.target`, for `navigate`. */
export const ASSISTANT_ACTION_TARGET_VALUES = [
  "workspace",
  "review",
  "privacy",
  "admin",
  "editor",
] as const;

/**
 * `ResourceId` exactly (api-v1.yaml): the assistant's ids are checked against the contract's own
 * alphabet, which is narrower than the BFF's generic `isId` (no `.` and no `:`).
 */
export const RESOURCE_ID_PATTERN = /^[A-Za-z0-9_-]{1,64}$/;

/** `AssistantMessageRequest.message` and `AssistantReply.text` bounds. */
export const ASSISTANT_MESSAGE_MAX = 2000;
export const ASSISTANT_REPLY_MAX = 8000;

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

/**
 * `Activation.mode`. Three named custody arrangements, and the UI offers no fourth: there is no
 * "automatic" mode and no fallback between them, because a silent move from a local model to an
 * external provider is exactly what the privacy rules forbid.
 */
export const PROVIDER_MODE_VALUES = ["A_local", "B_tenant_provider", "C_platform_key"] as const;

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

/**
 * `Finding.severity`, least to most serious.
 *
 * The ORDER is load-bearing and is why this is a tuple and not a set: the Audit Center sorts
 * findings by it, and a severity whose rank the UI guessed would put a `critical` below an
 * `info`. `tests/audit-contracts.test.ts` reads `schemas/finding.json` off disk and fails if the
 * membership drifts — it cannot check the order, because a JSON Schema `enum` does not express
 * one, so the ranking is this app's documented reading of the contract's vocabulary.
 */
export const FINDING_SEVERITY_VALUES = ["info", "low", "medium", "high", "critical"] as const;

/** `Finding.type`. Fourteen named problems and an `other`; the UI invents no fifteenth. */
export const FINDING_TYPE_VALUES = [
  "contradiction",
  "unsupported_statement",
  "missing_mandatory_field",
  "inconsistent_amount",
  "inconsistent_date",
  "expired_validity",
  "duplicate_clause",
  "unsigned_document",
  "illegible_page",
  "outdated_reference",
  "incomplete_procedure",
  "policy_violation",
  "formatting_defect",
  "other",
] as const;

/**
 * `Finding.status`. The last three require a `review_record_id` per the schema's `allOf`, so a
 * finding cannot be shown as resolved without the proof that a human decided.
 */
export const FINDING_STATUS_VALUES = [
  "open",
  "acknowledged",
  "resolved",
  "dismissed",
  "false_positive",
] as const;

/** `Finding.detected_by`. `human` and `rule` are not agents, and the surface says which. */
export const DETECTED_BY_VALUES = ["auditor", "verifier", "analyzer", "human", "rule"] as const;

/**
 * `Claim.support`. The Analysis Center's central distinction: an inferred claim may never be
 * rendered as extracted, and a missing one carries neither a value nor a statement.
 */
export const CLAIM_SUPPORT_VALUES = ["extracted", "inferred", "missing"] as const;

/** `Claim.verification`. The Verifier may demote a claim; it may never rewrite `support`. */
export const CLAIM_VERIFICATION_VALUES = [
  "unverified",
  "supported",
  "partial",
  "unsupported",
  "contradicted",
] as const;

/** `Claim.missing_reason`. Why a field was looked for and not found — the falsifiable part. */
export const CLAIM_MISSING_REASON_VALUES = [
  "not_present",
  "illegible",
  "page_needs_review",
  "out_of_scope",
  "retrieval_empty",
  "access_denied",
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
  "storage_unavailable",
  "internal_error",
] as const;

// --------------------------------------------------------------- contract patterns
/** ReviewDecision.reason_key. No underscore: a key with one is refused by the API. */
export const REASON_KEY_PATTERN = /^[a-z0-9.]+$/;
/** ExportRequest.locale. */
export const EXPORT_LOCALE_PATTERN = /^[a-z]{2}(-[A-Z]{2})?$/;
/** Document.content_hash and Provenance.source_hash. */
export const CONTENT_HASH_PATTERN = /^sha256:[0-9a-f]{64}$/;

/**
 * `CorpusMappingRequest.document_type`. A code from the tenant's own vocabulary, never a string
 * lifted out of a document — which is what keeps a filename or a sentence out of that column.
 */
export const DOCUMENT_TYPE_PATTERN = /^[a-z0-9_]{1,64}$/;

/**
 * `corpus_id` in an admin path. The OpenAPI path parameter only bounds the length, but the API's
 * own `CorpusId` constrains the alphabet (`documents/corpora.py`); the BFF mirrors the tighter of
 * the two, so a value the API would refuse never leaves here.
 */
export const CORPUS_ID_PATTERN = /^[A-Za-z0-9_-]{1,64}$/;

/** Narrows an unknown to one of a contract enum's values. */
export function isOneOf<T extends string>(
  values: readonly T[],
  candidate: unknown,
): candidate is T {
  return typeof candidate === "string" && (values as readonly string[]).includes(candidate);
}
