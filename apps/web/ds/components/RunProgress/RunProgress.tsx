"use client";

import { useId, type CSSProperties } from "react";

import { useI18n } from "../../i18n/index";
import { uiMessageKeys as k } from "../../i18n/keys";
import { VisuallyHidden } from "../../a11y/index";
import { AlertOctagonIcon, CheckIcon, DotIcon, RingIcon } from "../../icons/index";

/** Agent run progress, fed by AG-UI events.
 *
 *  Readable as text with all motion disabled: the bar is a redundant view of a
 *  percentage and a state word that are both written out. Step changes are
 *  announced politely, never assertively, so a long run does not interrupt a
 *  reviewer mid-sentence. Step names are i18n keys, never agent output. */

export type RunState =
  | "queued" | "accepted" | "planning" | "running"
  | "awaiting_review" | "completed" | "failed" | "cancelled";

export type RunStepState = "pending" | "active" | "done" | "failed";

export interface RunStep {
  /** Stable step id; the label is resolved from `labelKey`. */
  readonly id: string;
  readonly labelKey: string;
  readonly state: RunStepState;
  readonly attempt?: number | undefined;
}

export interface RunProgressProps {
  readonly state: RunState;
  /** 0-1, as in the AG-UI `step_progress` event. */
  readonly progress?: number | undefined;
  readonly steps?: readonly RunStep[] | undefined;
  readonly className?: string | undefined;
}

const STATE_KEYS: Record<RunState, string> = {
  queued: k.run.stateQueued,
  accepted: k.run.stateAccepted,
  planning: k.run.statePlanning,
  running: k.run.stateRunning,
  awaiting_review: k.run.stateAwaitingReview,
  completed: k.run.stateCompleted,
  failed: k.run.stateFailed,
  cancelled: k.run.stateCancelled,
};

const STEP_KEYS: Record<RunStepState, string> = {
  pending: k.run.stepPending,
  active: k.run.stepActive,
  done: k.run.stepDone,
  failed: k.run.stepFailed,
};

function StepIcon({ state }: { readonly state: RunStepState }) {
  if (state === "done") return <CheckIcon className="dga-icon" />;
  if (state === "failed") return <AlertOctagonIcon className="dga-icon" />;
  if (state === "active") return <DotIcon className="dga-icon" />;
  return <RingIcon className="dga-icon" />;
}

const clamp01 = (n: number): number => Math.min(Math.max(n, 0), 1);

export function RunProgress({ state, progress, steps, className }: RunProgressProps) {
  const { t } = useI18n();
  const headingId = useId();
  const stateLabel = t(STATE_KEYS[state]);
  const fraction = progress === undefined ? undefined : clamp01(progress);
  const percent = fraction === undefined ? undefined : Math.round(fraction * 100);
  const valueText =
    percent === undefined ? stateLabel : `${stateLabel} — ${t(k.run.progress, { percent })}`;

  return (
    <section
      className={`dga-run${className ? ` ${className}` : ""}`}
      aria-labelledby={headingId}
      data-state={state}
    >
      <header className="dga-run__head">
        <h3 className="dga-run__heading" id={headingId}>{t(k.run.heading)}</h3>

        <p className={`dga-run__state dga-run__state--${state}`}>
          <span>{stateLabel}</span>
          {percent === undefined ? null : (
            <span className="dga-run__percent">{t(k.run.progress, { percent })}</span>
          )}
        </p>
      </header>

      <div
        className="dga-progress-track"
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        /* Omitted while indeterminate, which is how a queued run must read. */
        aria-valuenow={percent}
        aria-valuetext={valueText}
        aria-labelledby={headingId}
      >
        <div
          className="dga-progress-fill"
          data-indeterminate={percent === undefined ? "true" : "false"}
          style={percent === undefined ? undefined : { inlineSize: `${percent}%` }}
        />
      </div>

      {/* Polite: a run can emit many events; it must not hijack the reader. */}
      <div aria-live="polite" aria-atomic="true" className="dga-visually-hidden">
        {valueText}
      </div>

      {steps === undefined || steps.length === 0 ? null : (
        <ol className="dga-run__steps">
          {steps.map((step, index) => (
            <li
              key={step.id}
              className={`dga-run-step dga-run-step--${step.state}`}
              data-step-state={step.state}
              /* Position in the run, read by the stagger and the rule's grow delay. */
              style={{ "--i": index } as CSSProperties}
            >
              {/* The connecting rule; the finished part of the run is drawn in. */}
              <span className="dga-run-step__rule" aria-hidden="true" />
              <span className="dga-run-step__index dga-ref" aria-hidden="true">
                {String(index + 1).padStart(2, "0")}
              </span>
              <span className="dga-run-step__marker">
                <StepIcon state={step.state} />
              </span>
              <span className="dga-run-step__body">
                <span className="dga-run-step__label">{t(step.labelKey)}</span>
                {/* The state word, so colour is never the only carrier. */}
                <span className="dga-run-step__state">
                  <VisuallyHidden>{" — "}</VisuallyHidden>
                  {t(STEP_KEYS[step.state])}
                </span>
              </span>
              <span className="dga-run-step__meta">
                <span className="dga-ref">{step.id}</span>
                {step.attempt === undefined || step.attempt <= 1 ? null : (
                  <span className="dga-ref">{t(k.run.attempt, { attempt: step.attempt })}</span>
                )}
              </span>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
