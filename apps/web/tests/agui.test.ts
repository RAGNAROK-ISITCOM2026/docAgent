import { strict as assert } from "node:assert";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import {
  EMPTY_RUN_VIEW,
  applyAguiFrame,
  decodeAguiFrame,
  runEventsUrl,
  type RunView,
} from "../lib/agui.ts";

/** What the API mints (ADR 0019). The fixture was a uuid, which no real frame ever carries. */
const RUN = "run-3f2504e04f8941d39a0c0305e82c3301";

function frame(extra: Record<string, unknown>): string {
  return JSON.stringify({
    event: "step_started",
    run_id: RUN,
    correlation_id: "corr-0001-abcd",
    sequence: 0,
    emitted_at: "2026-12-02T10:15:00Z",
    ...extra,
  });
}

test("decodes a contract-shaped server event", () => {
  const decoded = decodeAguiFrame(frame({ step_id: "ocr-extract", sequence: 7 }));
  assert.ok(decoded);
  assert.equal(decoded.name, "step_started");
  assert.equal(decoded.runId, RUN);
  assert.equal(decoded.stepId, "ocr-extract");
  assert.equal(decoded.sequence, 7);
});

test("accepts the reduced OpenAPI projection that names the field `step`", () => {
  const decoded = decodeAguiFrame(frame({ step: "analyze" }));
  assert.equal(decoded?.stepId, "analyze");
});

test("refuses a frame that is not valid JSON or not an object", () => {
  assert.equal(decodeAguiFrame("{not json"), null);
  assert.equal(decodeAguiFrame(""), null);
  assert.equal(decodeAguiFrame("null"), null);
  assert.equal(decodeAguiFrame('"a string"'), null);
});

test("refuses an unknown event name - the stream is not a generic channel", () => {
  assert.equal(decodeAguiFrame(frame({ event: "drop_table" })), null);
  assert.equal(decodeAguiFrame(frame({ event: 7 })), null);
});

test("refuses a malformed run id", () => {
  // The run id is opaque (ADR 0019), so this no longer asserts a uuid — `not-a-uuid` is a
  // legitimate opaque id and asserting its refusal is what made the decoder drop every real
  // frame. What must still be refused is anything that is not a bounded, inert identifier.
  assert.equal(decodeAguiFrame(frame({ run_id: "../../etc/passwd" })), null);
  assert.equal(decodeAguiFrame(frame({ run_id: "run id" })), null);
  assert.equal(decodeAguiFrame(frame({ run_id: "" })), null);
  assert.equal(decodeAguiFrame(frame({ run_id: "a".repeat(65) })), null);
  assert.equal(decodeAguiFrame(frame({ run_id: "run-<script>" })), null);
  assert.equal(decodeAguiFrame(frame({ run_id: 42 })), null);
});

test("accepts the prefixed run id the API actually emits", () => {
  const decoded = decodeAguiFrame(frame({ run_id: "run-0f1e2d3c4b5a69788796a5b4c3d2e1f0" }));
  assert.equal(decoded?.runId, "run-0f1e2d3c4b5a69788796a5b4c3d2e1f0");
});

test("builds a same-origin resume URL and omits the cursor for the initial connection", () => {
  assert.equal(runEventsUrl(RUN, null), `/api/runs/${RUN}/events`);
  assert.equal(runEventsUrl(RUN, 12), `/api/runs/${RUN}/events?last_sequence=12`);
});

test("refuses a frame with no usable correlation id", () => {
  assert.equal(decodeAguiFrame(frame({ correlation_id: "short" })), null);
  assert.equal(decodeAguiFrame(frame({ correlation_id: 1234 })), null);
});

/**
 * Read off the schema rather than hardcoded, because the bug this pins was a *narrower* local
 * copy of a contract rule. A literal here would have reproduced the mistake: the decoder capped
 * `correlation_id` at 64 while the contract allows 128, so a legal frame was dropped and the run
 * timeline went empty with no error reported anywhere.
 */
test("accepts every correlation id the event schema allows, to its full length", () => {
  const schema = JSON.parse(
    readFileSync(
      new URL("../../../packages/contracts/schemas/agui-event.json", import.meta.url),
      "utf8",
    ),
  ) as {
    $defs: {
      serverEvent: {
        properties: { correlation_id: { minLength: number; maxLength: number; pattern: string } };
      };
    };
  };
  const rule = schema.$defs.serverEvent.properties.correlation_id;
  assert.equal(rule.pattern, "^[A-Za-z0-9._-]{8,128}$", "the schema's rule moved; re-read it");

  // The shortest and the longest id the contract permits must both decode.
  for (const length of [rule.minLength, rule.maxLength]) {
    const id = "a".repeat(length);
    assert.ok(
      decodeAguiFrame(frame({ correlation_id: id })),
      `a ${length}-character correlation id must not drop the frame`,
    );
  }

  // One past the ceiling is still refused, so widening did not become "anything goes".
  assert.equal(decodeAguiFrame(frame({ correlation_id: "a".repeat(rule.maxLength + 1) })), null);
  // And the alphabet stayed closed: `:` is not in the contract's character class.
  assert.equal(decodeAguiFrame(frame({ correlation_id: "corr:0001:abcd" })), null);
});

test("drops fields outside their contract pattern instead of passing them on", () => {
  const decoded = decodeAguiFrame(
    frame({ step_id: "NOT valid", progress: 4, error_code: "Not-A-Code" }),
  );
  assert.ok(decoded);
  assert.equal(decoded.stepId, null);
  assert.equal(decoded.progress, null);
  assert.equal(decoded.errorCode, null);
});

test("a run starts with no steps, then tracks each one honestly", () => {
  let view: RunView = EMPTY_RUN_VIEW;
  assert.deepEqual(view.steps, []);

  view = applyAguiFrame(view, decodeAguiFrame(frame({ step_id: "ocr", sequence: 0 }))!);
  assert.deepEqual(view.steps, [{ id: "ocr", state: "running", progress: 0 }]);

  view = applyAguiFrame(
    view,
    decodeAguiFrame(frame({ event: "step_progress", step_id: "ocr", progress: 0.5, sequence: 1 }))!,
  );
  assert.equal(view.steps[0]?.progress, 0.5);

  view = applyAguiFrame(
    view,
    decodeAguiFrame(frame({ event: "step_finished", step_id: "ocr", sequence: 2 }))!,
  );
  assert.deepEqual(view.steps, [{ id: "ocr", state: "finished", progress: 1 }]);
});

test("step order follows the plan's execution order", () => {
  let view: RunView = EMPTY_RUN_VIEW;
  for (const [index, step] of ["structure", "analyze", "audit"].entries()) {
    view = applyAguiFrame(view, decodeAguiFrame(frame({ step_id: step, sequence: index }))!);
  }
  assert.deepEqual(
    view.steps.map((step) => step.id),
    ["structure", "analyze", "audit"],
  );
});

test("a replayed or out-of-order frame is idempotent", () => {
  let view: RunView = EMPTY_RUN_VIEW;
  view = applyAguiFrame(view, decodeAguiFrame(frame({ step_id: "ocr", sequence: 5 }))!);
  const after = applyAguiFrame(
    view,
    decodeAguiFrame(frame({ event: "step_finished", step_id: "ocr", sequence: 3 }))!,
  );
  assert.equal(after, view, "an older sequence must change nothing");
  assert.equal(after.steps[0]?.state, "running");
});

test("a forward jump in the shared journal sequence is not reported as a gap", () => {
  // `sequence` is one identity column for every run, so another run's frames sit in between.
  let view: RunView = EMPTY_RUN_VIEW;
  view = applyAguiFrame(view, decodeAguiFrame(frame({ step_id: "a", sequence: 0 }))!);
  view = applyAguiFrame(view, decodeAguiFrame(frame({ step_id: "b", sequence: 4 }))!);
  assert.equal(view.gapDetected, false);
  assert.equal(view.sequence, 4);
});

test("the run state is read from the event name when the journal row carries none", () => {
  const cases: Array<[Record<string, unknown>, string]> = [
    [{ event: "run_accepted" }, "accepted"],
    [{ event: "step_started", step_id: "retrieve" }, "running"],
    [{ event: "approval_required" }, "awaiting_review"],
    [{ event: "run_completed" }, "completed"],
    [{ event: "run_cancelled" }, "cancelled"],
    [{ event: "step_failed", error_code: "unhandled_worker_error" }, "failed"],
  ];
  for (const [extra, expected] of cases) {
    const view = applyAguiFrame(EMPTY_RUN_VIEW, decodeAguiFrame(frame(extra))!);
    assert.equal(view.runState, expected, JSON.stringify(extra));
  }
});

test("a node's own failure does not mark the whole run failed", () => {
  const view = applyAguiFrame(
    EMPTY_RUN_VIEW,
    decodeAguiFrame(frame({ event: "step_failed", step_id: "extract_claims" }))!,
  );
  assert.equal(view.steps[0]?.state, "failed");
  assert.equal(view.runState, null);
});

test("step_failed marks the step but does not end the run", () => {
  const view = applyAguiFrame(
    EMPTY_RUN_VIEW,
    decodeAguiFrame(
      frame({
        event: "step_failed",
        step_id: "ocr",
        state: "failed",
        error_code: "render_failed",
      }),
    )!,
  );
  assert.equal(view.steps[0]?.state, "failed");
  assert.equal(view.runState, "failed");
  assert.equal(view.errorCode, "render_failed");
  assert.equal(view.terminal, null, "a failed step is not a terminal run state");
});

test("approval_required raises the review gate and keeps it raised", () => {
  let view: RunView = EMPTY_RUN_VIEW;
  view = applyAguiFrame(view, decodeAguiFrame(frame({ event: "approval_required" }))!);
  assert.equal(view.approvalRequired, true);
  view = applyAguiFrame(view, decodeAguiFrame(frame({ step_id: "x", sequence: 1 }))!);
  assert.equal(view.approvalRequired, true, "a later step must not clear the gate");
});

test("run_completed and run_cancelled are the only terminal states", () => {
  for (const event of ["run_completed", "run_cancelled"]) {
    const view = applyAguiFrame(EMPTY_RUN_VIEW, decodeAguiFrame(frame({ event }))!);
    assert.equal(view.terminal, event);
  }
});

test("no field on the view model can carry document content", () => {
  // The schema is closed and has no content field; a frame that smuggles one must not surface
  // it. This is the log-leak test for the stream: the projection is an allowlist.
  const decoded = decodeAguiFrame(
    frame({ step_id: "ocr", body: "excerpt", filename: "contrat.pdf" }),
  );
  assert.ok(decoded);
  assert.deepEqual(Object.keys(decoded).sort(), [
    "errorCode",
    "event",
    "name",
    "progress",
    "reasonKey",
    "runId",
    "runState",
    "sequence",
    "stepId",
  ]);
});
