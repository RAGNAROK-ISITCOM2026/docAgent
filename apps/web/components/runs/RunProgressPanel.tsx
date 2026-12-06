"use client";

import type { CSSProperties } from "react";
import { useEffect, useRef } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { RunProgressTimeline, type RunState, type RunStep, type RunStepState } from "@/components/ui";
// Icons are not re-exported by components/ui.ts; the glyph comes from the design system directly.
import { LockIcon } from "@/ds";
import { useRunStream } from "@/hooks/use-run-stream";
import { translator } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";
import { messageKeyFor } from "@/lib/bff/errors";
import type { Run } from "@/lib/contracts";
import type { StepState } from "@/lib/agui";

// The stream's step vocabulary and the timeline's differ by one name each; the mapping is
// explicit so a new state cannot be silently rendered as "pending".
const STEP_STATE: Record<StepState, RunStepState> = {
  pending: "pending",
  running: "active",
  finished: "done",
  failed: "failed",
};

const UI_STEP_KEY: Record<StepState, string> = {
  pending: "ui.run.step.pending",
  running: "ui.run.step.active",
  finished: "ui.run.step.done",
  failed: "ui.run.step.failed",
};

/**
 * Renders AG-UI frames as they arrive. The initial `run` comes from GET /runs/{run_id}, so a
 * reload shows the real state at once instead of an empty timeline, and the stream only moves
 * it forward.
 */
export function RunProgressPanel({ run, locale }: { run: Run; locale: Locale }) {
  const router = useRouter();
  const t = translator(locale);
  const { view, status } = useRunStream(run.run_id);
  const refreshedFailureSequence = useRef<number | null>(null);

  useEffect(() => {
    refreshedFailureSequence.current = null;
  }, [run.run_id]);

  const steps: RunStep[] = view.steps.map((step) => ({
    id: step.id,
    labelKey: UI_STEP_KEY[step.state],
    state: STEP_STATE[step.state],
  }));

  // A completed stream wins over the state the page was rendered with; otherwise the API's
  // own state is the truth, because it is the one that survives a reload.
  const state: RunState = (view.terminal === "run_completed"
    ? "completed"
    : view.terminal === "run_cancelled"
      ? "cancelled"
      : view.approvalRequired
        ? "awaiting_review"
        : (view.runState ?? run.state));

  useEffect(() => {
    // The durable journal intentionally omits run state from replayed rows. A settling event is
    // therefore followed by an authoritative run read, so the counters and the review flag the
    // page shows are the API's, not the ones it was first rendered with.
    const settling =
      view.lastEvent === "step_failed" ||
      view.lastEvent === "approval_required" ||
      view.lastEvent === "run_completed" ||
      view.lastEvent === "run_cancelled";
    if (
      view.runId !== run.run_id ||
      !settling ||
      view.sequence < 0 ||
      refreshedFailureSequence.current === view.sequence
    ) {
      return;
    }
    refreshedFailureSequence.current = view.sequence;
    router.refresh();
  }, [router, run.run_id, view.lastEvent, view.runId, view.sequence]);

  const last = view.steps.at(-1);

  return (
    <section className="stack run-view" aria-labelledby="run-title">
      <div className="page-head run-head motion-rise">
        <h2 id="run-title" className="run-title">
          {t("run.title")}
        </h2>
        <div className="run-status-line">
          {/* The connection state is stated in words: a silent stream is not
              "loading". It needs no label - the word is the whole message. */}
          <span className={`dga-chip stream-${status}`} role="status" aria-live="polite">
            {t(`run.stream.${status}`)}
          </span>
          <dl className="meta-row">
            <div className="meta-item">
              <dt className="meta-label">{t("run.toolCalls")}</dt>
              <dd className="meta-value">{run.tool_calls_used ?? 0}</dd>
            </div>
          </dl>
        </div>
      </div>

      {view.gapDetected ? <p className="blocked">{t("run.stream.gap")}</p> : null}
      {/* The human-review gate is policy, not progress: it carries a lock so it
          reads as a stop even without its colour. */}
      {run.review_required ? (
        <div className="run-gate motion-rise" style={{ "--i": 1 } as CSSProperties}>
          <LockIcon className="dga-icon run-gate__icon" />
          <p>{t("run.reviewRequired")}</p>
        </div>
      ) : null}
      {view.approvalRequired ? (
        <div className="run-gate motion-rise" role="status" style={{ "--i": 1 } as CSSProperties}>
          <LockIcon className="dga-icon run-gate__icon" />
          <p>{t("run.approvalRequired")}</p>
        </div>
      ) : null}

      {steps.length === 0 ? (
        <div className="state-card motion-rise" style={{ "--i": 2 } as CSSProperties}>
          <p className="muted">
            {t("run.stream.noEvents", { state: t(`run.state.${state}`) })}
          </p>
        </div>
      ) : (
        <div className="panel run-timeline motion-rise" style={{ "--i": 2 } as CSSProperties}>
          <RunProgressTimeline
            state={state}
            steps={steps}
            {...(last ? { progress: last.progress } : {})}
          />
        </div>
      )}

      {view.errorCode ? (
        <p role="alert" className="dga-error-text">
          {t(messageKeyFor(view.errorCode))}
        </p>
      ) : null}

      <p>
        <Link className="dga-button dga-button--primary press" href={`/review/${run.run_id}`}>
          {t("run.openReview")}
        </Link>
      </p>
    </section>
  );
}

export function RunCompletionRefresh({ runId }: { runId: string }) {
  const router = useRouter();
  const refreshed = useRef(false);
  const { view } = useRunStream(runId);

  useEffect(() => {
    refreshed.current = false;
  }, [runId]);

  useEffect(() => {
    const settled =
      view.terminal !== null ||
      view.lastEvent === "step_failed" ||
      view.runState === "completed" ||
      view.runState === "failed" ||
      view.runState === "cancelled" ||
      view.runState === "awaiting_review";
    if (view.runId !== runId || !settled || refreshed.current) return;
    refreshed.current = true;
    router.refresh();
  }, [router, runId, view.lastEvent, view.runId, view.runState, view.terminal]);

  return null;
}
