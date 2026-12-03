import { strict as assert } from "node:assert";
import { test } from "node:test";
import { EMPTY_RUN_VIEW, applyAguiFrame, decodeAguiFrame, type RunView } from "../lib/agui.ts";

const RUN = "3f2504e0-4f89-41d3-9a0c-0305e82c3301";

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
  assert.equal(decodeAguiFrame(frame({ run_id: "../../etc/passwd" })), null);
  assert.equal(decodeAguiFrame(frame({ run_id: "not-a-uuid" })), null);
});

test("refuses a frame with no usable correlation id", () => {
  assert.equal(decodeAguiFrame(frame({ correlation_id: "short" })), null);
  assert.equal(decodeAguiFrame(frame({ correlation_id: 1234 })), null);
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

test("a missing sequence is disclosed as a gap, not silently absorbed", () => {
  let view: RunView = EMPTY_RUN_VIEW;
  view = applyAguiFrame(view, decodeAguiFrame(frame({ step_id: "a", sequence: 0 }))!);
  assert.equal(view.gapDetected, false);
  view = applyAguiFrame(view, decodeAguiFrame(frame({ step_id: "b", sequence: 4 }))!);
  assert.equal(view.gapDetected, true, "sequence jumped 0 -> 4");
});

test("step_failed marks the step but does not end the run", () => {
  const view = applyAguiFrame(
    EMPTY_RUN_VIEW,
    decodeAguiFrame(frame({ event: "step_failed", step_id: "ocr", error_code: "render_failed" }))!,
  );
  assert.equal(view.steps[0]?.state, "failed");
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
    "sequence",
    "stepId",
  ]);
});
