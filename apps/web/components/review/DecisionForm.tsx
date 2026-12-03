"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { ReviewActions, type ReviewReasonOption } from "@/components/ui";
import { useWriteKey } from "@/hooks/use-write-key";
import { translator } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";
import type { ReviewDecision } from "@/lib/contracts";

// Catalogue keys matching ReviewDecision.reason_key's `^[a-z0-9.]+$`. Free text is never the
// audited reason: a formatted message could carry an excerpt into the decision log.
const REASONS: readonly ReviewReasonOption[] = [
  { reasonKey: "review.reason.evidence.insufficient", forDecisions: ["reject", "request_changes"] },
  { reasonKey: "review.reason.citation.mismatch", forDecisions: ["reject", "request_changes"] },
  { reasonKey: "review.reason.policy.violation", forDecisions: ["reject"] },
  { reasonKey: "review.reason.accepted.asis", forDecisions: ["approve"] },
];

type Phase =
  | { kind: "idle" }
  | { kind: "sending" }
  | { kind: "done" }
  | { kind: "error"; messageKey: string };

/**
 * Records the human review that policy imposes. Only a reviewer can submit: the BFF refuses
 * otherwise and the API re-decides. Nothing here can remove the gate.
 */
export function DecisionForm({
  runId,
  locale,
  canReview,
}: {
  runId: string;
  locale: Locale;
  canReview: boolean;
}) {
  const t = translator(locale);
  const router = useRouter();
  const [phase, setPhase] = useState<Phase>({ kind: "idle" });
  const [writeKey, rotateWriteKey] = useWriteKey();

  const reviewerOnly = (
    <p className="review-decision__lock">
      <svg viewBox="0 0 16 16" aria-hidden="true" className="review-glyph">
        <rect x="3" y="7" width="10" height="7" rx="1.5" fill="none" stroke="currentColor" strokeWidth="1.5" />
        <path d="M5.5 7V5a2.5 2.5 0 0 1 5 0v2" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
      </svg>
      {t("review.decision.forbidden")}
    </p>
  );

  if (!canReview) {
    return <div className="review-decision review-decision--locked">{reviewerOnly}</div>;
  }

  async function submit(decision: ReviewDecision) {
    setPhase({ kind: "sending" });

    const response = await fetch(`/api/runs/${runId}/review`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      // The component already produced a contract-shaped ReviewDecision; the BFF revalidates it
      // and rebuilds the payload, so the key below never reaches `ReviewDecision` itself
      // (`additionalProperties: false`) — it travels in the `Idempotency-Key` header.
      body: JSON.stringify({ ...decision, idempotency_key: writeKey() }),
    });

    if (!response.ok) {
      const body: unknown = await response.json().catch(() => null);
      setPhase({
        kind: "error",
        messageKey:
          typeof body === "object" && body !== null && "message_key" in body
            ? String((body as { message_key: unknown }).message_key)
            : "error.unexpected",
      });
      return;
    }

    setPhase({ kind: "done" });
    rotateWriteKey();
    router.refresh();
  }

  return (
    <section className="review-decision" aria-labelledby="decision-title">
      <h2 id="decision-title" className="review-rail__title">{t("review.decision.title")}</h2>

      <ReviewActions
        reasons={REASONS}
        onSubmit={submit}
        pending={phase.kind === "sending"}
      />

      <div className="form-feedback">
        <p role="status" aria-live="polite" className={phase.kind === "done" ? "notice" : ""}>
          {phase.kind === "done" ? t("review.decision.recorded") : null}
        </p>
        <p role="alert" className={phase.kind === "error" ? "dga-error-text" : ""}>
          {phase.kind === "error" ? t(phase.messageKey) : null}
        </p>
      </div>

      {reviewerOnly}
    </section>
  );
}
