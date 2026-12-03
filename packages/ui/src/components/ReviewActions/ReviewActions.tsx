"use client";

import { useId, useState } from "react";

import type { ReviewDecision } from "../../contracts.js";
import { useI18n } from "../../i18n/index.js";
import { uiMessageKeys as k } from "../../i18n/keys.js";
import { AlertOctagonIcon, CheckIcon, ModifiedIcon } from "../../icons/index.js";

/** The human review decision.
 *
 *  `reason_key` is an i18n key chosen from an allowlist the surface provides -
 *  never free text, so a reason can never echo document content into an audit
 *  record. The optional note is free text, bounded to the contract's 1000 chars;
 *  this component stores and logs nothing.
 *
 *  Reject and request_changes cannot be submitted without a reason. */

export const REVIEW_NOTE_MAX_LENGTH = 1000;

type Decision = ReviewDecision["decision"];

export interface ReviewReasonOption {
  /** Must match the contract pattern `^[a-z0-9.]+$`. */
  readonly reasonKey: string;
  /** Decisions this reason is offered for; omit to offer it for all. */
  readonly forDecisions?: readonly Decision[] | undefined;
}

export interface ReviewActionsProps {
  readonly reasons: readonly ReviewReasonOption[];
  readonly onSubmit: (decision: ReviewDecision) => void;
  readonly onCancel?: (() => void) | undefined;
  /** True while the surface's BFF call is in flight. */
  readonly pending?: boolean | undefined;
  readonly className?: string | undefined;
}

const DECISIONS: readonly { readonly value: Decision; readonly labelKey: string }[] = [
  { value: "approve", labelKey: k.review.approve },
  { value: "reject", labelKey: k.review.reject },
  { value: "request_changes", labelKey: k.review.requestChanges },
];

function DecisionIcon({ value }: { readonly value: Decision }) {
  if (value === "approve") return <CheckIcon className="dga-icon" />;
  if (value === "reject") return <AlertOctagonIcon className="dga-icon" />;
  return <ModifiedIcon className="dga-icon" />;
}

export function ReviewActions({
  reasons,
  onSubmit,
  onCancel,
  pending,
  className,
}: ReviewActionsProps) {
  const { t } = useI18n();
  const groupId = useId();
  const reasonId = `${groupId}-reason`;
  const noteId = `${groupId}-note`;
  const errorId = `${groupId}-error`;

  const [decision, setDecision] = useState<Decision>("approve");
  const [reasonKey, setReasonKey] = useState("");
  const [note, setNote] = useState("");
  const [showError, setShowError] = useState(false);

  const available = reasons.filter(
    (r) => r.forDecisions === undefined || r.forDecisions.includes(decision),
  );
  // A negative decision without a stated reason is not a reviewable record.
  const reasonRequired = decision !== "approve";
  const reasonMissing = reasonRequired && reasonKey === "";

  const submit = () => {
    if (reasonMissing) {
      setShowError(true);
      return;
    }
    const trimmed = note.trim();
    onSubmit({
      decision,
      reason_key: reasonKey,
      ...(trimmed === "" ? {} : { note: trimmed.slice(0, REVIEW_NOTE_MAX_LENGTH) }),
    } as ReviewDecision);
  };

  return (
    <form
      className={`dga-review${className ? ` ${className}` : ""}`}
      onSubmit={(event) => {
        event.preventDefault();
        submit();
      }}
    >
      <fieldset className="dga-review__fieldset">
        <legend className="dga-review__legend">{t(k.review.legend)}</legend>

        <div className="dga-review__choices">
          {DECISIONS.map(({ value, labelKey }) => {
            const id = `${groupId}-${value}`;
            return (
              <div className="dga-review__choice" key={value}>
                <input
                  type="radio"
                  id={id}
                  name={groupId}
                  value={value}
                  className="dga-review__radio"
                  checked={decision === value}
                  disabled={pending === true}
                  onChange={() => {
                    setDecision(value);
                    setReasonKey("");
                    setShowError(false);
                  }}
                />
                <label
                  className={`dga-review__choice-label dga-review__choice-label--${value}`}
                  htmlFor={id}
                >
                  <DecisionIcon value={value} />
                  <span>{t(labelKey)}</span>
                </label>
              </div>
            );
          })}
        </div>
      </fieldset>

      <div className="dga-review__field">
        <label className="dga-field-label" htmlFor={reasonId}>
          {t(k.review.reasonLabel)}
          {reasonRequired ? <span aria-hidden="true">{" *"}</span> : null}
        </label>
        <select
          id={reasonId}
          className="dga-control"
          value={reasonKey}
          required={reasonRequired}
          aria-required={reasonRequired}
          aria-invalid={showError && reasonMissing ? true : undefined}
          aria-describedby={showError && reasonMissing ? errorId : undefined}
          disabled={pending === true}
          onChange={(event) => {
            setReasonKey(event.target.value);
            setShowError(false);
          }}
        >
          <option value="">{t(k.review.reasonPlaceholder)}</option>
          {available.map((r) => (
            <option key={r.reasonKey} value={r.reasonKey}>
              {t(r.reasonKey)}
            </option>
          ))}
        </select>
        {showError && reasonMissing ? (
          <p className="dga-error-text" id={errorId} role="alert">
            {t(k.review.reasonRequired)}
          </p>
        ) : null}
      </div>

      <div className="dga-review__field">
        <label className="dga-field-label" htmlFor={noteId}>{t(k.review.noteLabel)}</label>
        <textarea
          id={noteId}
          className="dga-control"
          rows={3}
          maxLength={REVIEW_NOTE_MAX_LENGTH}
          value={note}
          disabled={pending === true}
          aria-describedby={`${noteId}-help`}
          onChange={(event) => setNote(event.target.value)}
        />
        <p className="dga-help" id={`${noteId}-help`}>{t(k.review.noteHelp)}</p>
      </div>

      <div className="dga-review__actions">
        <button
          type="submit"
          className="dga-button dga-button--primary"
          disabled={pending === true}
        >
          {t(pending === true ? k.review.pending : k.review.submit)}
        </button>
        {onCancel === undefined ? null : (
          <button
            type="button"
            className="dga-button"
            disabled={pending === true}
            onClick={onCancel}
          >
            {t(k.review.cancel)}
          </button>
        )}
      </div>
    </form>
  );
}
