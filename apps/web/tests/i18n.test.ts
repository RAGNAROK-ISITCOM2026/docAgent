import { strict as assert } from "node:assert";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import {
  DEFAULT_LOCALE,
  LOCALES,
  directionOf,
  directionOfLanguage,
  isLocale,
  negotiate,
} from "../lib/i18n/config.ts";

test("French is the default locale and lays out left to right", () => {
  assert.equal(DEFAULT_LOCALE, "fr");
  assert.equal(directionOf("fr"), "ltr");
});

test("Arabic is a first-class locale and lays out right to left", () => {
  assert.ok(LOCALES.includes("ar"));
  assert.equal(directionOf("ar"), "rtl");
});

test("per-block direction follows the block's own language, for bilingual documents", () => {
  assert.equal(directionOfLanguage("ar"), "rtl");
  assert.equal(directionOfLanguage("ar-TN"), "rtl");
  assert.equal(directionOfLanguage("AR_MA"), "rtl");
  assert.equal(directionOfLanguage("he"), "rtl");
  assert.equal(directionOfLanguage("fa"), "rtl");
  assert.equal(directionOfLanguage("fr"), "ltr");
  assert.equal(directionOfLanguage("fr-CA"), "ltr");
  assert.equal(directionOfLanguage("en"), "ltr");
});

test("an absent or unknown block language falls back to ltr, never to `auto`", () => {
  assert.equal(directionOfLanguage(null), "ltr");
  assert.equal(directionOfLanguage(undefined), "ltr");
  assert.equal(directionOfLanguage(""), "ltr");
  assert.equal(directionOfLanguage("zz"), "ltr");
});

test("isLocale accepts only a supported locale", () => {
  assert.equal(isLocale("fr"), true);
  assert.equal(isLocale("ar"), true);
  assert.equal(isLocale("en"), true);
  // Still a closed set: a language we do not ship is not a locale.
  assert.equal(isLocale("de"), false);
  assert.equal(isLocale("FR"), false);
  assert.equal(isLocale(null), false);
  assert.equal(isLocale(undefined), false);
});

test("negotiates the highest-weighted supported language", () => {
  assert.equal(negotiate("ar"), "ar");
  assert.equal(negotiate("ar-TN,ar;q=0.9"), "ar");
  assert.equal(negotiate("fr-FR,fr;q=0.9,ar;q=0.1"), "fr");
  // English is a shipped locale now, so it wins when it is the highest-weighted entry instead
  // of being skipped in favour of a lower-weighted one.
  assert.equal(negotiate("en-GB,en;q=0.9,ar;q=0.8"), "en");
  assert.equal(negotiate("en-US,en;q=0.9,fr;q=0.5,ar;q=0.8"), "en");
  assert.equal(negotiate("ar;q=0.9,en;q=0.8"), "ar");
});

test("falls back to the default for an absent or unsupported header", () => {
  assert.equal(negotiate(null), "fr");
  assert.equal(negotiate(""), "fr");
  assert.equal(negotiate("de,es,it"), "fr");
});

test("a malformed or oversized Accept-Language cannot crash negotiation", () => {
  assert.ok(isLocale(negotiate(";;;q=")));
  assert.ok(isLocale(negotiate("ar;q=notanumber")));
  assert.ok(isLocale(negotiate("x".repeat(5000))));
  assert.ok(isLocale(negotiate(`${"a,".repeat(2000)}ar`)));
});

test("every catalog exposes exactly the same keys", () => {
  // Driven by LOCALES rather than a hardcoded pair: adding a locale must not be able to add an
  // unchecked catalog, which is exactly how a half-translated language ships.
  const keysOf = (locale: string): string[] =>
    Object.keys(
      JSON.parse(readFileSync(new URL(`../messages/${locale}.json`, import.meta.url), "utf8")),
    ).sort();

  const reference = keysOf(DEFAULT_LOCALE);
  assert.ok(reference.length > 0, "the default catalog must not be empty");
  for (const locale of LOCALES) {
    if (locale === DEFAULT_LOCALE) continue;
    assert.deepEqual(keysOf(locale), reference, `${locale}.json must match ${DEFAULT_LOCALE}.json`);
  }
});

test("every catalog value is a non-empty string", () => {
  for (const locale of LOCALES) {
    const catalog = JSON.parse(
      readFileSync(new URL(`../messages/${locale}.json`, import.meta.url), "utf8"),
    );
    for (const [key, value] of Object.entries(catalog)) {
      assert.equal(typeof value, "string", `${locale}/${key} must be a string`);
      assert.ok((value as string).length > 0, `${locale}/${key} must not be empty`);
    }
  }
});

test("both catalogs carry a message for every contract error code", () => {
  const codes = [
    "authorization_denied", "tenant_isolation_violation", "corpus_blocked",
    "retrieval_budget_exceeded", "no_evidence", "structure_selection_failed",
    "render_failed", "field_invariant_violated", "chunking_failed", "embedding_failed",
    "embedding_budget_exceeded", "quota_exceeded", "back_pressure_active",
    "document_quarantined", "antivirus_unavailable", "unsupported_media_type",
    "payload_too_large", "page_limit_exceeded", "duration_limit_exceeded",
    "provider_not_activated", "provider_unavailable", "provider_budget_exceeded",
    "endpoint_refused", "validation_failed", "not_found", "conflict",
    "review_required", "erasure_incomplete", "internal_error",
  ];
  for (const locale of LOCALES) {
    const catalog = JSON.parse(
      readFileSync(new URL(`../messages/${locale}.json`, import.meta.url), "utf8"),
    );
    for (const code of codes) {
      assert.ok(`error.${code}` in catalog, `${locale} is missing error.${code}`);
    }
  }
});

/** Every `t(`prefix.${enumValue}`)` call site in the app, with the contract enum it indexes.
 *  A new enum value that nobody translated must fail here, not render as a bare key. */
const DYNAMIC_KEYS: Record<string, readonly string[]> = {
  "document.state.": [
    "quarantined", "scanning", "accepted", "extracting", "ready",
    "needs_review", "rejected", "erased",
  ],
  "workspace.upload.sensitivity.": ["public", "internal", "confidential", "sensitive"],
  "app.locale.": ["fr", "ar"],
  "privacy.request.kind.": [
    "access", "rectification", "erasure", "restriction", "portability", "objection",
  ],
  "privacy.request.scope.": ["document", "subject", "corpus"],
  "privacy.state.": ["open", "in_progress", "completed", "failed"],
  "privacy.store.action.": [
    "delete", "anonymise", "pseudonymise", "replay-on-restore", "not-applicable",
  ],
  "privacy.store.state.": ["pending", "done", "failed", "unverifiable"],
  "review.decision.": ["approve", "reject", "request_changes"],
  "review.reason.": [
    "evidence.insufficient", "citation.mismatch", "policy.violation", "accepted.asis",
  ],
  "review.section.status.": ["supported", "partial", "unsupported"],
  "run.state.": [
    "accepted", "planning", "running", "awaiting_review", "completed", "failed", "cancelled",
  ],
  // JOB_STATE_VALUES. The Review Queue renders a job state beside a run state, and the two are
  // different enums: a succeeded job can still own a run that awaits a decision.
  "job.state.": [
    "queued", "held", "running", "succeeded", "failed", "cancelled", "dead_lettered",
  ],
  // PROVIDER_MODE_VALUES, interpolated by the activation form's radio group.
  "admin.providers.mode.": ["A_local", "B_tenant_provider", "C_platform_key"],
  // The two reasons an export artefact is absent, interpolated by `ExportArtifact`. Neither is
  // an error: 404 is "not written yet" and 409 is "still rendering".
  "review.artifact.pending.": ["title", "body"],
  "review.artifact.rendering.": ["title", "body"],
  "run.step.": ["pending", "running", "finished", "failed"],
  "run.stream.": ["connecting", "live", "reconnecting", "closed"],
  // `BaselineState` in lib/evaluation/baselines.ts, interpolated twice per state by the
  // Evaluation Dashboard: once for the word, once for the one-line gloss beside the count. An
  // untranslated state would render as `evaluation.state.unmeasured` on the one surface whose
  // entire purpose is to say `unmeasured` legibly.
  "evaluation.state.": ["measured", "unmeasured", "unverified", "unstated"],
  "evaluation.state.measured": [".what"],
  "evaluation.state.unmeasured": [".what"],
  "evaluation.state.unverified": [".what"],
  "evaluation.state.unstated": [".what"],
  // `FAMILIES`: the group headings over the registry tables.
  "evaluation.family.": ["ocr", "rag", "agent", "platform", "gate"],
  // The four panels spec 12 names for that surface, plus the row that says a panel has no file.
  "evaluation.panels.": ["ocr", "retrieval", "faithfulness", "cost", "noFile"],
  // `BaselineRegistry`'s two unreadable reasons. Distinct messages on purpose: "the files are
  // not here" must not render as "nothing was measured".
  "evaluation.unreadable.": ["title", "not_found", "not_readable"],

  // ---- Audit Center. Every family below is interpolated from a contract enum, and the enums
  // live in `schemas/finding.json`, which `openapi/api-v1.yaml` does not reference — so
  // `tests/contracts-drift.test.ts` cannot see them and `tests/audit-contracts.test.ts` reads
  // them off the schema file instead. These entries keep the *catalogues* in step with the same
  // vocabulary, so a finding type nobody translated cannot reach a reviewer as a bare key.
  "audit.severity.": ["info", "low", "medium", "high", "critical"],
  "audit.status.": ["open", "acknowledged", "resolved", "dismissed", "false_positive"],
  "audit.type.": [
    "contradiction", "unsupported_statement", "missing_mandatory_field", "inconsistent_amount",
    "inconsistent_date", "expired_validity", "duplicate_clause", "unsigned_document",
    "illegible_page", "outdated_reference", "incomplete_procedure", "policy_violation",
    "formatting_defect", "other",
  ],
  "audit.detectedBy.": ["auditor", "verifier", "analyzer", "human", "rule"],
  // `AuditSummary` counters, read from `FindingPage.counts`.
  "audit.summary.": ["findings", "open", "closed"],
  // `PatchWorkbench`: BLOCK_DECISION_VALUES and REPORT_VERSION_ORIGIN_VALUES, interpolated per
  // section and per history row, plus the catalogue keys it sends as `reason_key`.
  "editor.patch.state.": ["pending", "accepted", "rejected"],
  "editor.origin.": ["generated", "patched", "restored"],
  "editor.section.": ["accepted", "rejected"],
  "editor.patch.reason.": ["saved"],
  "editor.restore.reason.": ["requested"],

  // ---- Analysis Center. `Claim.support` is the load-bearing one: an inferred claim may never
  // be rendered as extracted, so all three words have to exist in all three locales.
  "analysis.support.": ["extracted", "inferred", "missing"],
  "analysis.verification.": [
    "unverified", "supported", "partial", "unsupported", "contradicted",
  ],
  "analysis.missing.": [
    "not_present", "illegible", "page_needs_review", "out_of_scope", "retrieval_empty",
    "access_denied", "unstated",
  ],
  "analysis.producedBy.": ["analyzer", "auditor", "editor", "verifier", "structurer", "human"],
  // `CLAIM_GROUPS` in lib/analysis/claims.ts. Each group needs a heading AND a lead, because the
  // lead is what says how the group was derived — without it a reader cannot tell that "Dates"
  // means "claims whose value is shaped like a date" rather than a field the API returned.
  "analysis.group.": ["missing", "date", "amount", "entity", "flag", "statement"],
  "analysis.group.missing": [".lead"],
  "analysis.group.date": [".lead"],
  "analysis.group.amount": [".lead"],
  "analysis.group.entity": [".lead"],
  "analysis.group.flag": [".lead"],
  "analysis.group.statement": [".lead"],
  "analysis.unpublished.": ["title", "body", "built"],
};

test("every dynamic key family resolves for every enum value, in both locales", () => {
  for (const locale of LOCALES) {
    const catalog = JSON.parse(
      readFileSync(new URL(`../messages/${locale}.json`, import.meta.url), "utf8"),
    );
    for (const [prefix, values] of Object.entries(DYNAMIC_KEYS)) {
      for (const value of values) {
        assert.ok(`${prefix}${value}` in catalog, `${locale} is missing ${prefix}${value}`);
      }
    }
  }
});

test("every document and run state enum value has a label in both locales", () => {
  const documentStates = [
    "quarantined", "scanning", "accepted", "extracting", "ready",
    "needs_review", "rejected", "erased",
  ];
  const runStates = [
    "accepted", "planning", "running", "awaiting_review", "completed", "failed", "cancelled",
  ];
  const sensitivities = ["public", "internal", "confidential", "sensitive"];
  const sectionStatuses = ["supported", "partial", "unsupported"];

  for (const locale of LOCALES) {
    const catalog = JSON.parse(
      readFileSync(new URL(`../messages/${locale}.json`, import.meta.url), "utf8"),
    );
    for (const state of documentStates) {
      assert.ok(`document.state.${state}` in catalog, `${locale}: document.state.${state}`);
    }
    for (const state of runStates) {
      assert.ok(`run.state.${state}` in catalog, `${locale}: run.state.${state}`);
    }
    for (const level of sensitivities) {
      assert.ok(
        `workspace.upload.sensitivity.${level}` in catalog,
        `${locale}: sensitivity ${level}`,
      );
    }
    for (const status of sectionStatuses) {
      assert.ok(
        `review.section.status.${status}` in catalog,
        `${locale}: review.section.status.${status}`,
      );
    }
  }
});

test("every reviewer reason key satisfies ReviewDecision.reason_key and is translated", () => {
  // api-v1.yaml constrains `reason_key` to `^[a-z0-9.]+$` — no underscore. A key the BFF would
  // reject must not be offerable in the UI, and an untranslated one must not reach a reviewer.
  const source = readFileSync(
    new URL("../components/review/DecisionForm.tsx", import.meta.url),
    "utf8",
  );
  const keys = [...source.matchAll(/reasonKey: "([^"]+)"/g)].map((match) => match[1]);
  assert.ok(keys.length > 0, "no reason keys found - the scan is broken, not the component");

  for (const locale of LOCALES) {
    const catalog = JSON.parse(
      readFileSync(new URL(`../messages/${locale}.json`, import.meta.url), "utf8"),
    );
    for (const key of keys) {
      assert.match(key!, /^[a-z0-9.]+$/, `${key} violates the contract pattern`);
      assert.ok(key! in catalog, `${locale} is missing ${key}`);
    }
  }
});

test("both bundles cover every ui.* key packages/ui declares", () => {
  // The design system holds no catalog: it resolves its labels from what the app supplies, so a
  // key it declares and the catalogues omit renders as a bare key on screen.
  const keysSource = readFileSync(
    new URL("../ds/i18n/keys.ts", import.meta.url),
    "utf8",
  );
  const required = [...keysSource.matchAll(/"(ui\.[a-z0-9_.]+)"/g)].map((match) => match[1]);
  assert.ok(required.length > 50, `expected the full ui key set, found ${required.length}`);

  for (const locale of LOCALES) {
    const catalog = JSON.parse(
      readFileSync(new URL(`../messages/${locale}.json`, import.meta.url), "utf8"),
    );
    for (const key of required) {
      assert.ok(key! in catalog, `${locale} is missing ${key}`);
    }
  }
});
