import {
  AGUI_EVENT_VALUES,
  RUN_STATE_VALUES,
  type AguiEvent,
  type Run,
} from "./contracts";

// The frames carry identifiers, state and progress only (schemas/agui-event.json). Decoding is
// defensive anyway: a field that is not in the contract is dropped rather than handed to a
// component, and a frame that is not contract-shaped is discarded rather than rendered.
export type AguiEventName = (typeof AGUI_EVENT_VALUES)[number];

/** A run is over only on these two. `step_failed` is a step outcome, not the end of the run. */
export const TERMINAL_EVENTS: readonly AguiEventName[] = ["run_completed", "run_cancelled"];

function isEventName(value: unknown): value is AguiEventName {
  return typeof value === "string" && (AGUI_EVENT_VALUES as readonly string[]).includes(value);
}

function isRunState(value: unknown): value is Run["state"] {
  return typeof value === "string" && (RUN_STATE_VALUES as readonly string[]).includes(value);
}

// Opaque, per ADR 0019. This was a uuid check, which rejected `run-<32hex>` — every frame the
// API actually emits — so the timeline stayed empty for the whole of a real run.
const RUN_ID = /^[A-Za-z0-9_.:-]{1,64}$/;
const STEP_ID = /^[a-z0-9_-]{1,64}$/;
const ERROR_CODE = /^[a-z_]{1,64}$/;
const KEY = /^[a-z0-9._]{1,128}$/;
/**
 * Exactly `schemas/agui-event.json`'s `correlation_id`, which is the authority for a frame.
 *
 * It was `{8,64}` and admitted `:`, so it was wrong in both directions: a contract-legal id of
 * 65-128 characters made `decodeAguiFrame` return null and the frame was dropped — the same
 * failure mode as the uuid check above, where a too-narrow pattern emptied the whole timeline —
 * while a colon, which the contract forbids, was accepted. Deliberately NOT shared with
 * `lib/session.ts`'s constant of the same name: that one validates an inbound request header and
 * is this app's own rule, not the event schema's.
 */
const CORRELATION_ID = /^[A-Za-z0-9._-]{8,128}$/;

export function runEventsUrl(runId: string, lastSequence: number | null): string {
  const path = `/api/runs/${encodeURIComponent(runId)}/events`;
  return lastSequence === null ? path : `${path}?last_sequence=${lastSequence}`;
}

/**
 * One decoded frame. `sequence` is the contract's monotonic counter, lifted out so a gap after
 * a reconnect is detected instead of silently skipped; `stepId` is lifted the same way.
 * Neither is a wire shape — the event itself stays the contract type.
 */
export type AguiFrame = {
  readonly event: AguiEvent;
  readonly name: AguiEventName;
  readonly runId: string;
  readonly sequence: number;
  readonly stepId: string | null;
  readonly progress: number | null;
  readonly runState: Run["state"] | null;
  readonly errorCode: string | null;
  readonly reasonKey: string | null;
};

export function decodeAguiFrame(raw: string): AguiFrame | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return null;
  }
  if (typeof parsed !== "object" || parsed === null) return null;
  const f = parsed as Record<string, unknown>;

  const name = f["event"];
  const runId = f["run_id"];
  if (!isEventName(name)) return null;
  if (typeof runId !== "string" || !RUN_ID.test(runId)) return null;

  const correlationId = f["correlation_id"];
  if (typeof correlationId !== "string" || !CORRELATION_ID.test(correlationId)) return null;

  const sequence = f["sequence"];
  const progress = f["progress"];
  const state = f["state"];
  const errorCode = f["error_code"];
  const reasonKey = f["reason_key"];
  // `step_id` in schemas/agui-event.json; `step` in the reduced OpenAPI projection.
  const stepId = typeof f["step_id"] === "string" ? f["step_id"] : f["step"];

  return {
    event: parsed as AguiEvent,
    name,
    runId,
    sequence: typeof sequence === "number" && Number.isInteger(sequence) && sequence >= 0 ? sequence : 0,
    stepId: typeof stepId === "string" && STEP_ID.test(stepId) ? stepId : null,
    progress: typeof progress === "number" && progress >= 0 && progress <= 1 ? progress : null,
    runState: isRunState(state) ? state : null,
    errorCode: typeof errorCode === "string" && ERROR_CODE.test(errorCode) ? errorCode : null,
    reasonKey: typeof reasonKey === "string" && KEY.test(reasonKey) ? reasonKey : null,
  };
}

/** "pending" is a real state. A step we have not heard from is not a spinner forever. */
export type StepState = "pending" | "running" | "finished" | "failed";

export type RunStep = {
  readonly id: string;
  readonly state: StepState;
  readonly progress: number;
};

export type RunView = {
  readonly runId: string | null;
  readonly lastEvent: AguiEventName | null;
  /** Insertion order is the order the plan executed in. */
  readonly steps: readonly RunStep[];
  readonly approvalRequired: boolean;
  readonly terminal: AguiEventName | null;
  readonly runState: Run["state"] | null;
  readonly errorCode: string | null;
  readonly reasonKey: string | null;
  /** Highest sequence applied, and whether anything was missing before it. */
  readonly sequence: number;
  readonly gapDetected: boolean;
};

export const EMPTY_RUN_VIEW: RunView = {
  runId: null,
  lastEvent: null,
  steps: [],
  approvalRequired: false,
  terminal: null,
  runState: null,
  errorCode: null,
  reasonKey: null,
  sequence: -1,
  gapDetected: false,
};

/**
 * The run state an event implies, for frames that carry none.
 *
 * The durable journal stores the event name but not `state` (composition `PostgresEventJournal`),
 * so over SSE `frame.runState` is always null. Reading the state from the name is what lets a
 * surface see that a run halted for review or failed without waiting for a reload. A run-level
 * `step_failed` is the one with no step id: a node's own failure names its node.
 */
function impliedRunState(frame: AguiFrame): Run["state"] | null {
  switch (frame.name) {
    case "run_accepted":
      return "accepted";
    case "approval_required":
      return "awaiting_review";
    case "run_completed":
      return "completed";
    case "run_cancelled":
      return "cancelled";
    case "step_failed":
      return frame.stepId === null ? "failed" : null;
    case "step_started":
    case "step_progress":
    case "step_finished":
      return "running";
    default:
      return null;
  }
}

/** Pure reducer, so every transition is unit-testable without a socket. */
export function applyAguiFrame(view: RunView, frame: AguiFrame): RunView {
  // Replayed frames are idempotent.
  if (frame.sequence <= view.sequence && view.sequence >= 0) return view;
  // A forward jump is NOT a gap: `sequence` is one identity column shared by every run of every
  // tenant, so a run's own frames are spaced by whatever else was journalled in between. Treating
  // `+1` as the only legal step raised "frames were missed" whenever two runs overlapped. A
  // reconnect resumes from the last applied cursor, so nothing is skipped on the client's side.
  const gapDetected = view.gapDetected;

  const steps: RunStep[] = view.steps.map((step) => ({ ...step }));
  const touch = (state: StepState, progress?: number) => {
    if (frame.stepId === null) return;
    const index = steps.findIndex((step) => step.id === frame.stepId);
    const previous = index >= 0 ? steps[index] : undefined;
    const next: RunStep = {
      id: frame.stepId,
      state,
      progress: progress ?? previous?.progress ?? 0,
    };
    if (index >= 0) steps[index] = next;
    else steps.push(next);
  };

  switch (frame.name) {
    case "step_started":
      touch("running", 0);
      break;
    case "step_progress":
      touch("running", frame.progress ?? 0);
      break;
    case "step_finished":
      touch("finished", 1);
      break;
    case "step_failed":
      touch("failed");
      break;
    default:
      break;
  }

  return {
    runId: frame.runId,
    lastEvent: frame.name,
    steps,
    approvalRequired: frame.name === "approval_required" ? true : view.approvalRequired,
    terminal: TERMINAL_EVENTS.includes(frame.name) ? frame.name : view.terminal,
    runState: frame.runState ?? impliedRunState(frame) ?? view.runState,
    errorCode: frame.errorCode ?? view.errorCode,
    reasonKey: frame.reasonKey ?? view.reasonKey,
    sequence: frame.sequence,
    gapDetected,
  };
}
