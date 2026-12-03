"use client";

import Link from "next/link";
import { RunProgressTimeline, type RunState, type RunStep, type RunStepState } from "@/components/ui";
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
  const t = translator(locale);
  const { view, status } = useRunStream(run.run_id);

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
        : run.state) as RunState;

  const last = view.steps.at(-1);

  return (
    <section className="stack" aria-labelledby="run-title">
      <h2 id="run-title">{t("run.title")}</h2>

      <p className="row">
        {/* The connection state is stated in words: a silent stream is not "loading". */}
        <span role="status" aria-live="polite">
          {t(`run.stream.${status}`)}
        </span>
        <span className="muted">
          {t("run.toolCalls")}: {run.tool_calls_used ?? 0}
        </span>
      </p>

      {view.gapDetected ? <p className="blocked">{t("run.stream.gap")}</p> : null}
      {run.review_required ? <p className="notice">{t("run.reviewRequired")}</p> : null}
      {view.approvalRequired ? (
        <p className="notice" role="status">
          {t("run.approvalRequired")}
        </p>
      ) : null}

      {steps.length === 0 ? (
        <p className="muted">{t("run.stream.noEvents")}</p>
      ) : (
        <RunProgressTimeline
          state={state}
          steps={steps}
          {...(last ? { progress: last.progress } : {})}
        />
      )}

      {view.errorCode ? <p role="alert">{t(messageKeyFor(view.errorCode))}</p> : null}

      <p>
        <Link href={`/review/${run.run_id}`}>{t("run.openReview")}</Link>
      </p>
    </section>
  );
}
