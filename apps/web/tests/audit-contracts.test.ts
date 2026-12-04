import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import {
  CLAIM_MISSING_REASON_VALUES,
  CLAIM_SUPPORT_VALUES,
  CLAIM_VERIFICATION_VALUES,
  DETECTED_BY_VALUES,
  FINDING_SEVERITY_VALUES,
  FINDING_STATUS_VALUES,
  FINDING_TYPE_VALUES,
  type AnalysisClaim as Claim,
} from "../lib/contracts.ts";
import {
  CLAIM_GROUPS,
  auditCoverage,
  classifyClaim,
  groupClaims,
  isClaim,
} from "../lib/analysis/claims.ts";
import { severityRank } from "../components/audit/Severity.tsx";

/**
 * The Audit and Analysis Centres render six contract enums that the drift gate cannot see.
 *
 * `tests/contracts-drift.test.ts` scans `openapi/api-v1.yaml` for `enum: [...]`, and
 * `schemas/finding.json` / `schemas/claim.json` are **not referenced from that document** — I1
 * has not declared the two paths yet. So the same guarantee is obtained the way W6-4 obtained it
 * when the AG-UI enum left the OpenAPI document behind a `$ref`: read the schema file off disk
 * and assert exact equality. A fifteenth finding type fails here rather than reaching a
 * reviewer's screen as a bare `audit.type.whatever`.
 *
 * The rest pins the two behaviours that would be silent if they broke: a claim with no citation
 * must not render, and `coverage`'s internal disagreement must be computed rather than left for
 * the reader to subtract.
 */

const SCHEMAS = new URL("../../../packages/contracts/schemas/", import.meta.url);

function schema(path: string): unknown {
  return JSON.parse(readFileSync(new URL(path, SCHEMAS), "utf8"));
}

/** Walks a parsed schema to the array at a property path, asserting each step exists. */
function arrayAt(root: unknown, path: readonly string[]): readonly string[] {
  let node: unknown = root;
  for (const step of path) {
    expect(typeof node, `${path.join("/")} stopped at ${step}`).toBe("object");
    node = (node as Record<string, unknown>)[step];
  }
  expect(Array.isArray(node), `${path.join("/")} is not an array`).toBe(true);
  return node as readonly string[];
}

describe("the finding and claim enums match the schema files on disk", () => {
  const finding = schema("finding.json");
  const claimSchema = schema("claim.json");

  test("Finding.severity", () => {
    // Exact set equality, sorted: the tuple's own ORDER is this app's ranking decision, because
    // a JSON Schema enum does not express one, and it is pinned separately below.
    expect([...FINDING_SEVERITY_VALUES].sort()).toEqual(
      [...arrayAt(finding, ["properties", "severity", "enum"])].sort(),
    );
  });

  test("Finding.type — all fourteen, exactly", () => {
    expect([...FINDING_TYPE_VALUES].sort()).toEqual(
      [...arrayAt(finding, ["properties", "type", "enum"])].sort(),
    );
  });

  test("Finding.status", () => {
    expect([...FINDING_STATUS_VALUES].sort()).toEqual(
      [...arrayAt(finding, ["properties", "status", "enum"])].sort(),
    );
  });

  test("Finding.detected_by", () => {
    expect([...DETECTED_BY_VALUES].sort()).toEqual(
      [...arrayAt(finding, ["properties", "detected_by", "enum"])].sort(),
    );
  });

  test("Claim.support, Claim.verification and Claim.missing_reason", () => {
    expect([...CLAIM_SUPPORT_VALUES].sort()).toEqual(
      [...arrayAt(claimSchema, ["properties", "support", "enum"])].sort(),
    );
    expect([...CLAIM_VERIFICATION_VALUES].sort()).toEqual(
      [...arrayAt(claimSchema, ["properties", "verification", "enum"])].sort(),
    );
    expect([...CLAIM_MISSING_REASON_VALUES].sort()).toEqual(
      [...arrayAt(claimSchema, ["properties", "missing_reason", "enum"])].sort(),
    );
  });

  test("evidence is required and non-empty, which is why an empty array is a disclosed defect", () => {
    // `FindingCard` renders "no provenance — this finding cannot be checked" for an empty array.
    // That branch is only correct while the schema actually forbids one.
    expect(arrayAt(finding, ["required"])).toContain("evidence");
    const evidence = (finding as { properties: Record<string, { minItems?: number }> }).properties[
      "evidence"
    ];
    expect(evidence?.minItems).toBe(1);
  });

  test("a claim's citations are required and non-empty", () => {
    // Same guarantee one level down, and the reason `isClaim` rejects an uncited claim.
    expect(arrayAt(claimSchema, ["required"])).toContain("citations");
    const citations = (claimSchema as { properties: Record<string, { minItems?: number }> })
      .properties["citations"];
    expect(citations?.minItems).toBe(1);
  });

  test("closing a finding requires a review record, which is why the badge demands one", () => {
    // `StatusBadge` refuses to show a closed state without `review_record_id`. That refusal is
    // only faithful while the schema's own conditional still says so.
    const conditionals = JSON.stringify((finding as { allOf?: unknown }).allOf ?? []);
    expect(conditionals).toContain("review_record_id");
    expect(conditionals).toContain("false_positive");
    expect(conditionals).toContain("dismissed");
    expect(conditionals).toContain("resolved");
  });
});

describe("severity ranking", () => {
  test("the order is least to most serious, and sorting puts critical on top", () => {
    expect(FINDING_SEVERITY_VALUES.map(severityRank)).toEqual([0, 1, 2, 3, 4]);
    const sorted = [...FINDING_SEVERITY_VALUES].sort((a, b) => severityRank(b) - severityRank(a));
    expect(sorted[0]).toBe("critical");
    expect(sorted.at(-1)).toBe("info");
  });

  test("an unrecognised severity sorts to the TOP, not away", () => {
    // Fail closed: a finding whose level this build does not know must not sink out of sight.
    expect(severityRank("catastrophic" as never)).toBeGreaterThan(severityRank("critical"));
  });
});

/** A minimal contract-shaped claim. `citations` has one entry because the schema demands one. */
function claim(overrides: Record<string, unknown> = {}): Claim {
  return {
    claim_id: "claim-1",
    field_key: "contract.end_date",
    support: "extracted",
    citations: [
      {
        document_id: "doc-1",
        version_id: "ver-1",
        source_hash: `sha256:${"a".repeat(64)}`,
        page_number: 4,
        block_id: "b-12",
      },
    ],
    confidence: 0.9,
    produced_by: "analyzer",
    ...overrides,
  } as Claim;
}

describe("claims are grouped by the shape of their value, never by their field key", () => {
  test("a missing claim is grouped by its support, whatever else it carries", () => {
    // Checked first in `classifyClaim`: the schema says a missing claim has no value, so there
    // is nothing to group it by, and even a stray value must not move it out of the group.
    expect(classifyClaim(claim({ support: "missing" }))).toBe("missing");
    expect(classifyClaim(claim({ support: "missing", value: 42, unit: "EUR" }))).toBe("missing");
  });

  test("an ISO date value is a date; a sentence that merely contains one is not", () => {
    expect(classifyClaim(claim({ value: "2026-12-03" }))).toBe("date");
    expect(classifyClaim(claim({ value: "2026-12-03T10:00:00Z" }))).toBe("date");
    expect(classifyClaim(claim({ value: "signed on 2026-12-03" }))).toBe("entity");
  });

  test("a number, or anything with a unit, is an amount", () => {
    expect(classifyClaim(claim({ value: 1200 }))).toBe("amount");
    expect(classifyClaim(claim({ value: "1 200,50", unit: "EUR" }))).toBe("amount");
    // A unit with no value is still a quantity that was looked for, not prose.
    expect(classifyClaim(claim({ unit: "EUR" }))).toBe("amount");
  });

  test("a boolean is a flag, a plain string is an entity, no value at all is a statement", () => {
    expect(classifyClaim(claim({ value: false }))).toBe("flag");
    expect(classifyClaim(claim({ value: "Acme SARL" }))).toBe("entity");
    expect(classifyClaim(claim({ statement: "The parties agree to renew." }))).toBe("statement");
    expect(classifyClaim(claim({ value: null }))).toBe("statement");
  });

  test("the field key never decides the group", () => {
    // The anti-convention assertion: `contract.end_date` names a date and here carries a company
    // name, and the group follows the value. Inferring a type from a key's spelling would make
    // the page depend on a naming convention no schema enforces.
    expect(classifyClaim(claim({ field_key: "contract.end_date", value: "Acme SARL" }))).toBe(
      "entity",
    );
    expect(classifyClaim(claim({ field_key: "invoice.total", value: "2026-01-01" }))).toBe("date");
  });

  test("grouping keeps every claim and loses none", () => {
    const claims = [
      claim({ claim_id: "a", value: 1 }),
      claim({ claim_id: "b", value: "2026-01-01" }),
      claim({ claim_id: "c", support: "missing" }),
      claim({ claim_id: "d", statement: "prose" }),
      claim({ claim_id: "e", value: true }),
      claim({ claim_id: "f", value: "Acme" }),
    ];
    const grouped = groupClaims(claims);
    const total = CLAIM_GROUPS.reduce((sum, group) => sum + (grouped.get(group)?.length ?? 0), 0);
    expect(total).toBe(claims.length);
  });

  test("`missing` is first in the group order, so an absence is not at the bottom of the page", () => {
    expect(CLAIM_GROUPS[0]).toBe("missing");
  });
});

describe("a claim with no citation never reaches the page", () => {
  test("an empty or absent citations array is rejected", () => {
    // The schema's own minItems: 1. An uncited value shown beside cited ones is the single
    // failure this product cannot afford, so it is refused at the boundary, not styled away.
    expect(isClaim(claim())).toBe(true);
    expect(isClaim({ ...claim(), citations: [] })).toBe(false);
    const withoutCitations = { ...(claim() as unknown as Record<string, unknown>) };
    delete withoutCitations["citations"];
    expect(isClaim(withoutCitations)).toBe(false);
  });

  test("a claim missing any required field is rejected", () => {
    for (const field of ["claim_id", "field_key", "support", "confidence", "produced_by"]) {
      const candidate = { ...(claim() as unknown as Record<string, unknown>) };
      delete candidate[field];
      expect(isClaim(candidate), `${field} should be required`).toBe(false);
    }
  });

  test("a support value outside the contract enum is rejected", () => {
    expect(isClaim({ ...claim(), support: "probably" })).toBe(false);
  });

  test("a non-object is rejected without throwing", () => {
    for (const value of [null, undefined, 0, "", [], "claim"]) {
      expect(isClaim(value)).toBe(false);
    }
  });
});

describe("coverage is reconciled, not just reprinted", () => {
  test("a requested field in no bucket is surfaced as unaccounted", () => {
    // The schema: "a key that appears in neither the claims nor the counters is a silent
    // omission, which is the failure mode this block exists to make visible."
    const audit = auditCoverage({ requested: 10, extracted: 4, inferred: 2, missing: 1 });
    expect(audit.accounted).toBe(7);
    expect(audit.unaccounted).toBe(3);
  });

  test("counters that agree leave nothing unaccounted", () => {
    expect(auditCoverage({ requested: 7, extracted: 4, inferred: 2, missing: 1 }).unaccounted).toBe(
      0,
    );
  });

  test("counters that over-account are reported as a disagreement, not clamped to zero", () => {
    // Clamping would hide that the API's own numbers do not add up.
    expect(auditCoverage({ requested: 2, extracted: 4, inferred: 0, missing: 0 }).unaccounted).toBe(
      -2,
    );
  });

  test("an absent coverage block reads as zeroes, never as undefined arithmetic", () => {
    const audit = auditCoverage(undefined);
    expect(audit.requested).toBe(0);
    expect(audit.unaccounted).toBe(0);
    expect(audit.pagesExamined).toBeNull();
    expect(audit.pagesNeedingReview).toBeNull();
  });

  test("page counts stay null when absent, so zero and unknown are not the same", () => {
    const audit = auditCoverage({
      requested: 1,
      extracted: 1,
      inferred: 0,
      missing: 0,
      pages_examined: 0,
      pages_needing_review: 3,
    });
    expect(audit.pagesExamined).toBe(0);
    expect(audit.pagesNeedingReview).toBe(3);
  });
});
