// The API plane's published shapes, not the agent's raw `AnalyzerOutput`:
// `GET /documents/{id}/analysis` serves `Analysis`, whose `Claim` allows an explicit null
// for `statement`, `value`, `unit` and `language` where the agent schema simply omits them.
// Typing against what the route actually returns keeps `isClaim` a real guard.
import type { AnalysisClaim as Claim, AnalysisCoverage } from "../contracts";

/**
 * Turning `AnalyzerOutput.claims` into the Analysis Center's panels.
 *
 * Spec 12 asks this surface for "entities, dates, amounts". The contract does **not** publish
 * those as three fields, and I did not ask for them: a second representation beside `claims`
 * would carry no provenance guarantee of its own, whereas `Claim.citations` is `minItems: 1` —
 * which is what makes every value on the page traceable to a page and a block.
 *
 * So the groups are *derived from the claims*, and from the shape of the value the contract
 * already carries rather than from a guess about what a field name means. The rules are declared
 * here, in one place, so they can be read and tested rather than scattered through JSX:
 *
 *  - `missing`   — `support === "missing"`. First, and its own group, because a negative claim is
 *                  the one a reader is most likely to miss and `missing_reason` is what makes it
 *                  falsifiable. It carries no value: the schema forbids one.
 *  - `date`      — a string value shaped like an ISO date.
 *  - `amount`    — a numeric value, or any value carrying a `unit`.
 *  - `flag`      — a boolean value.
 *  - `entity`    — any other string value: a named thing the document states.
 *  - `statement` — no value at all, only prose. A sentence, not a field.
 *
 * Nothing here reads `field_key` to decide a group. `field_key` is a stable key naming *what* is
 * claimed (`contract.end_date`, `invoice.total`), and inferring a type from its spelling would
 * make the grouping depend on a naming convention no schema enforces.
 */

export const CLAIM_GROUPS = ["missing", "date", "amount", "entity", "flag", "statement"] as const;
export type ClaimGroup = (typeof CLAIM_GROUPS)[number];

/** `2026-12-03`, optionally with a time. Anchored: a sentence containing a date is not a date. */
const ISO_DATE = /^\d{4}-\d{2}-\d{2}([T ]|$)/;

export function classifyClaim(claim: Claim): ClaimGroup {
  // A missing claim is grouped by its support, not by its value, because the schema says it has
  // no value to be grouped by. Checked first for exactly that reason.
  if (claim.support === "missing") return "missing";

  const value = claim.value;
  if (typeof value === "boolean") return "flag";
  if (typeof value === "number") return "amount";
  if (typeof value === "string") {
    if (ISO_DATE.test(value)) return "date";
    // A unit makes a string value a quantity even when it is not stored as a number.
    return typeof claim.unit === "string" && claim.unit.length > 0 ? "amount" : "entity";
  }
  // `value` absent or null. A unit without a value is still a quantity the analyser tried to
  // read, so it stays with the amounts rather than being demoted to prose.
  if (typeof claim.unit === "string" && claim.unit.length > 0) return "amount";
  return "statement";
}

/** Claims per group, keyed in `CLAIM_GROUPS` order. Empty groups are omitted by the caller. */
export function groupClaims(claims: readonly Claim[]): Map<ClaimGroup, Claim[]> {
  const grouped = new Map<ClaimGroup, Claim[]>(CLAIM_GROUPS.map((group) => [group, []]));
  for (const claim of claims) grouped.get(classifyClaim(claim))?.push(claim);
  return grouped;
}

/**
 * Shape check at the trust boundary.
 *
 * `GET /documents/{document_id}/analysis` is still in flight upstream, so a claim that is not
 * what `claim.json` declares is dropped rather than half-rendered — and the page discloses how
 * many it dropped. `citations` is checked for being a *non-empty* array because that is the
 * schema's own `minItems: 1`: a claim with no provenance is unverifiable, and rendering one would
 * put an uncited value on screen beside cited ones, which is the one thing this product must not
 * do.
 */
export function isClaim(value: unknown): value is Claim {
  if (typeof value !== "object" || value === null) return false;
  const candidate = value as Record<string, unknown>;
  const citations = candidate["citations"];
  return (
    typeof candidate["claim_id"] === "string" &&
    typeof candidate["field_key"] === "string" &&
    (candidate["support"] === "extracted" ||
      candidate["support"] === "inferred" ||
      candidate["support"] === "missing") &&
    typeof candidate["confidence"] === "number" &&
    typeof candidate["produced_by"] === "string" &&
    Array.isArray(citations) &&
    citations.length > 0
  );
}

export type CoverageAudit = {
  readonly requested: number;
  readonly extracted: number;
  readonly inferred: number;
  readonly missing: number;
  readonly accounted: number;
  /** `requested - accounted`. Positive means a requested field key is in no bucket at all. */
  readonly unaccounted: number;
  readonly pagesExamined: number | null;
  readonly pagesNeedingReview: number | null;
};

/**
 * Reconciles `coverage` against itself.
 *
 * The schema is explicit: "`coverage` must account for every requested field key; a key that
 * appears in neither the claims nor the counters is a silent omission, which is the failure mode
 * this block exists to make visible." So the surface computes the difference and shows it. A
 * panel that printed the four numbers side by side without subtracting them would leave the one
 * fact they were put there to expose for the reader to spot.
 *
 * It is a subtraction of numbers the API supplied, not an estimate: if the counters disagree the
 * page says they disagree, and by how much.
 */
export function auditCoverage(coverage: Partial<AnalysisCoverage> | undefined): CoverageAudit {
  const n = (value: unknown): number =>
    typeof value === "number" && Number.isFinite(value) ? value : 0;
  const requested = n(coverage?.requested);
  const extracted = n(coverage?.extracted);
  const inferred = n(coverage?.inferred);
  const missing = n(coverage?.missing);
  const accounted = extracted + inferred + missing;
  return {
    requested,
    extracted,
    inferred,
    missing,
    accounted,
    unaccounted: requested - accounted,
    pagesExamined: typeof coverage?.pages_examined === "number" ? coverage.pages_examined : null,
    pagesNeedingReview:
      typeof coverage?.pages_needing_review === "number" ? coverage.pages_needing_review : null,
  };
}
