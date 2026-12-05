"use client";

import { PipelineList } from "./PipelineList";
import { overlayRunSteps } from "./pipeline";
import { useRunStream } from "@/hooks/use-run-stream";
import { translator } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";
import { messageKeyFor } from "@/lib/bff/errors";
import type { Run } from "@/lib/contracts";

/**
 * The graph with one run's real state on it.
 *
 * Everything shown here was received: `run` comes from `GET /runs/{run_id}`, so a reload shows
 * the state the API vouches for, and the per-node states come from AG-UI frames the stream
 * actually delivered. Three honesty rules follow from that, and they are why this exists
 * instead of a progress bar:
 *
 *  1. A node the stream never named renders as *not reported*, never as *pending* — the
 *     contract does not promise one frame per node (`pipeline.ts`).
 *  2. A step id the stream *did* report that is not a node of the graph gets its own line
 *     rather than being dropped, so this panel is never quieter than the stream.
 *  3. A gap in `sequence` is stated. Reconnects resume from the last applied journal cursor, and
 *     the surface discloses a gap if the journal cannot supply every missed frame.
 *
 * No new motion: the one moving thing is the `stream-live` dot the status-chip rules already
 * define, and it stops under `prefers-reduced-motion`. Nothing here animates a node.
 */
export function LiveRunPipeline({ run, locale }: { run: Run; locale: Locale }) {
  const t = translator(locale);
  const { view, status } = useRunStream(run.run_id);
  const overlay = overlayRunSteps(view.steps);

  // A finished stream outranks the state the page was rendered with; otherwise the API's own
  // state is the truth, because it is the one that survives a reload.
  const state =
    view.terminal === "run_completed"
      ? "completed"
      : view.terminal === "run_cancelled"
        ? "cancelled"
        : view.approvalRequired
          ? "awaiting_review"
          : (view.runState ?? run.state);

  return (
    <div className="agents-live stack-tight">
      {/* One live region for the two facts that change on their own: the connection and the
          run's state. The list below is deliberately not a live region — re-announcing
          thirteen rows on every frame would bury the state it is trying to report. */}
      <div className="agents-live__status" role="status" aria-live="polite">
        <span className={`dga-chip stream-${status}`}>{t(`run.stream.${status}`)}</span>
        <span className="meta-item">
          <span className="meta-label">{t("agents.run.stateLabel")}</span>
          <span className="meta-value state-text" data-state={state}>
            {t(`run.state.${state}`)}
          </span>
        </span>
        <span className="meta-item">
          <span className="meta-label">{t("run.toolCalls")}</span>
          <span className="meta-value">{String(run.tool_calls_used ?? 0)}</span>
        </span>
      </div>

      {view.gapDetected ? <p className="note note--warn">{t("run.stream.gap")}</p> : null}
      {run.review_required ? <p className="note">{t("run.reviewRequired")}</p> : null}
      {view.approvalRequired ? <p className="note">{t("run.approvalRequired")}</p> : null}

      <PipelineList t={t} overlay={overlay} />

      <p className="subtle">{t("agents.run.notReported")}</p>

      {overlay.unmapped.length > 0 ? (
        <div className="stack-tight">
          <p className="subtle">{t("agents.run.unmapped")}</p>
          <p className="agents-node__tags">
            {overlay.unmapped.map((stepId) => (
              <code className="agents-node__key" key={stepId}>
                {stepId}
              </code>
            ))}
          </p>
        </div>
      ) : null}

      {view.errorCode ? (
        <p role="alert" className="dga-error-text">
          {t(messageKeyFor(view.errorCode))}
        </p>
      ) : null}
    </div>
  );
}
