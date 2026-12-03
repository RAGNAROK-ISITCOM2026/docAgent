"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { ReviewActions, type ReviewReasonOption } from "@/components/ui";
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

  if (!canReview) {
    return <p className="notice">{t("review.decision.forbidden")}</p>;
  }

  async function submit(decision: ReviewDecision) {
    setPhase({ kind: "sending" });

    const response = await fetch(`/api/runs/${runId}/review`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      // The component already produced a contract-shaped ReviewDecision; the BFF revalidates it.
      body: JSON.stringify(decision),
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
    router.refresh();
  }

  return (
    <section className="panel stack" aria-labelledby="decision-title">
      <div className="section-head">
        <h3 id="decision-title">{t("review.decision.title")}</h3>
      </div>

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
    </section>
  );
}
