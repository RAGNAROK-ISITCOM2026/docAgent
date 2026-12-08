import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import {
  AGUI_EVENT_VALUES,
  ASSISTANT_ACTION_KIND_VALUES,
  ASSISTANT_ACTION_TARGET_VALUES,
  ASSISTANT_LOCALE_VALUES,
  ASSISTANT_MESSAGE_STATE_VALUES,
  BLOCK_DECISION_VALUES,
  CONTENT_HASH_PATTERN,
  DOCUMENT_STATE_VALUES,
  ERROR_CODE_VALUES,
  EXPORT_FORMAT_VALUES,
  EXPORT_LOCALE_PATTERN,
  EXPORT_THEME_VALUES,
  JOB_KIND_VALUES,
  JOB_STATE_VALUES,
  PROVIDER_MODE_VALUES,
  REASON_KEY_PATTERN,
  REPORT_VERSION_ORIGIN_VALUES,
  REVIEW_DECISION_VALUES,
  RIGHTS_KIND_VALUES,
  RIGHTS_SCOPE_VALUES,
  RIGHTS_STATE_VALUES,
  RUN_STATE_VALUES,
  SECTION_STATUS_VALUES,
  SENSITIVITY_VALUES,
  STORE_ACTION_VALUES,
  STORE_STATE_VALUES,
  isOneOf,
} from "../lib/contracts.ts";

const CONTRACTS = new URL("../../../packages/contracts/", import.meta.url);
const OPENAPI = readFileSync(new URL("openapi/api-v1.yaml", CONTRACTS), "utf8");

/**
 * The BFF validates against these tuples at runtime, so a contract change that nobody mirrored
 * would silently start accepting or refusing the wrong value. Every tuple is matched against an
 * `enum: [...]` literal in the OpenAPI document itself: add a value upstream and this fails.
 * ReviewDecision is the exception: it references a standalone schema, which this file checks
 * separately so the review shape has one source of truth.
 */
function contractEnums(): ReadonlySet<string> {
  const found = new Set<string>();
  for (const match of OPENAPI.matchAll(/enum:\s*\[([^\]]*)\]/g)) {
    const values = match[1]!
      .split(",")
      .map((value) => value.trim().replace(/^["']|["']$/g, ""))
      .filter((value) => value.length > 0);
    if (values.length > 0) found.add([...values].sort().join("|"));
  }
  // Multi-line enums (the error code list) are declared in schemas/common/error.json.
  return found;
}

const ENUMS = contractEnums();

function assertMirrors(name: string, values: readonly string[]) {
  const fingerprint = [...values].sort().join("|");
  expect(
    ENUMS.has(fingerprint),
    `${name} does not match any enum in openapi/api-v1.yaml - got [${values.join(", ")}]`,
  ).toBe(true);
}

describe("enum tuples mirror openapi/api-v1.yaml", () => {
  test("the contract document was actually read", () => {
    expect(OPENAPI.length).toBeGreaterThan(1000);
    expect(ENUMS.size).toBeGreaterThan(10);
  });

  const cases: ReadonlyArray<readonly [string, readonly string[]]> = [
    ["SENSITIVITY_VALUES", SENSITIVITY_VALUES],
    ["DOCUMENT_STATE_VALUES", DOCUMENT_STATE_VALUES],
    ["JOB_KIND_VALUES", JOB_KIND_VALUES],
    ["JOB_STATE_VALUES", JOB_STATE_VALUES],
    ["RUN_STATE_VALUES", RUN_STATE_VALUES],
    ["SECTION_STATUS_VALUES", SECTION_STATUS_VALUES],
    ["EXPORT_FORMAT_VALUES", EXPORT_FORMAT_VALUES],
    ["EXPORT_THEME_VALUES", EXPORT_THEME_VALUES],
    ["ASSISTANT_MESSAGE_STATE_VALUES", ASSISTANT_MESSAGE_STATE_VALUES],
    ["ASSISTANT_LOCALE_VALUES", ASSISTANT_LOCALE_VALUES],
    ["ASSISTANT_ACTION_KIND_VALUES", ASSISTANT_ACTION_KIND_VALUES],
    ["ASSISTANT_ACTION_TARGET_VALUES", ASSISTANT_ACTION_TARGET_VALUES],
    ["RIGHTS_KIND_VALUES", RIGHTS_KIND_VALUES],
    ["RIGHTS_SCOPE_VALUES", RIGHTS_SCOPE_VALUES],
    ["RIGHTS_STATE_VALUES", RIGHTS_STATE_VALUES],
    ["STORE_ACTION_VALUES", STORE_ACTION_VALUES],
    ["STORE_STATE_VALUES", STORE_STATE_VALUES],
    ["PROVIDER_MODE_VALUES", PROVIDER_MODE_VALUES],
    ["BLOCK_DECISION_VALUES", BLOCK_DECISION_VALUES],
    ["REPORT_VERSION_ORIGIN_VALUES", REPORT_VERSION_ORIGIN_VALUES],
  ];

  for (const [name, values] of cases) {
    test(`${name} is the contract's enum`, () => assertMirrors(name, values));
  }
});

test("REVIEW_DECISION_VALUES mirrors the schema referenced by OpenAPI", () => {
  const ref = OPENAPI.match(/^\s+ReviewDecision:\n\s+\$ref:\s*"([^"]+)"/m)?.[1];
  if (!ref) throw new Error("OpenAPI ReviewDecision schema reference is missing");
  expect(ref).toBe("../schemas/review-decision.json");

  const target = new URL(ref, new URL("openapi/api-v1.yaml", CONTRACTS));
  const schema = JSON.parse(readFileSync(target, "utf8")) as {
    properties: { decision: { enum: string[] } };
  };
  expect([...REVIEW_DECISION_VALUES].sort()).toEqual([...schema.properties.decision.enum].sort());
});

test("ERROR_CODE_VALUES is exactly schemas/common/error.json", () => {
  const schema = JSON.parse(
    readFileSync(new URL("schemas/common/error.json", CONTRACTS), "utf8"),
  ) as { properties: { code: { enum: string[] } } };
  const contract = [...schema.properties.code.enum].sort();
  expect([...ERROR_CODE_VALUES].sort()).toEqual(contract);
});

/**
 * `AguiEvent` used to be inlined in `api-v1.yaml` and is now
 * `$ref: "../schemas/agui-event.json#/$defs/serverEvent"`, so the `enum: [...]` literal that
 * `contractEnums()` scans for is no longer in that document. Following the `$ref` is the fix;
 * dropping the tuple from the table without this would have left `lib/agui.ts`'s frame
 * validation — the thing that decides which events reach the run timeline — unguarded.
 *
 * Asserted as exact equality rather than "matches some enum in the document", which is stricter
 * than what it replaces: a ninth event added upstream now fails here instead of silently
 * matching a same-shaped enum elsewhere.
 */
test("AGUI_EVENT_VALUES is exactly schemas/agui-event.json serverEvent", () => {
  const schema = JSON.parse(
    readFileSync(new URL("schemas/agui-event.json", CONTRACTS), "utf8"),
  ) as { $defs: { serverEvent: { properties: { event: { enum: string[] } } } } };
  const contract = [...schema.$defs.serverEvent.properties.event.enum].sort();
  expect(contract.length).toBeGreaterThan(0);
  expect([...AGUI_EVENT_VALUES].sort()).toEqual(contract);
});

test("the contract patterns are the ones the API enforces", () => {
  // A reason_key with an underscore is rejected by the API; the UI must not be able to offer one.
  // Read from review-decision.json, where reason_key is declared. The old check searched the
  // OpenAPI text and only matched ReportSection's keys, which accept `_` since contract 1.5.0.
  const reviewDecision = JSON.parse(
    readFileSync(new URL("schemas/review-decision.json", CONTRACTS), "utf8"),
  ) as { properties: { reason_key: { pattern: string } } };
  expect(reviewDecision.properties.reason_key.pattern).toBe("^[a-z0-9.]+$");
  expect(REASON_KEY_PATTERN.test("review.reason.evidence.insufficient")).toBe(true);
  expect(REASON_KEY_PATTERN.test("review.reason.evidence_insufficient")).toBe(false);
  expect(REASON_KEY_PATTERN.test("Review.Reason")).toBe(false);

  expect(EXPORT_LOCALE_PATTERN.test("fr")).toBe(true);
  expect(EXPORT_LOCALE_PATTERN.test("ar")).toBe(true);
  expect(EXPORT_LOCALE_PATTERN.test("fr-FR")).toBe(true);
  expect(EXPORT_LOCALE_PATTERN.test("fr_FR")).toBe(false);
  expect(EXPORT_LOCALE_PATTERN.test("french")).toBe(false);

  expect(CONTENT_HASH_PATTERN.test(`sha256:${"a".repeat(64)}`)).toBe(true);
  expect(CONTENT_HASH_PATTERN.test(`sha256:${"A".repeat(64)}`)).toBe(false);
  expect(CONTENT_HASH_PATTERN.test("a".repeat(64))).toBe(false);
});

test("isOneOf narrows and refuses everything else", () => {
  expect(isOneOf(SENSITIVITY_VALUES, "sensitive")).toBe(true);
  for (const bad of ["Sensitive", "secret", "", null, undefined, 1, {}, ["sensitive"]]) {
    expect(isOneOf(SENSITIVITY_VALUES, bad)).toBe(false);
  }
});

test("unknown sensitivity is never silently widened", () => {
  // Fail closed: the contract has no "unknown" level, so an unrecognised value must land on
  // `sensitive` and never on `public` or `internal`.
  const fallback = (value: unknown) =>
    isOneOf(SENSITIVITY_VALUES, value) ? value : "sensitive";
  expect(fallback("public")).toBe("public");
  expect(fallback("unknown")).toBe("sensitive");
  expect(fallback(undefined)).toBe("sensitive");
  expect(fallback("")).toBe("sensitive");
});
