import type { Translate } from "@/lib/i18n/client";
import { FINDING_SEVERITY_VALUES, type Finding } from "@/lib/contracts";

export type Severity = Finding["severity"];
export type FindingStatus = Finding["status"];

/**
 * Severity as a word, a shape and a rank — in that order of importance.
 *
 * `ds/` publishes no severity badge (its README says so plainly), so this is a new vocabulary
 * rather than a restyle of `SectionStatusBadge`, whose `status` is supported/partial/unsupported.
 *
 * The rule it exists to satisfy: **severity is shown with shape and text, never colour alone.**
 * Each level carries a count of filled bars as well as its word, so the ranking survives a
 * greyscale print and a reader who cannot separate red from amber. The hue reinforces; it never
 * carries.
 */

/** Rank for sorting. Lower is less serious. */
export function severityRank(severity: Severity): number {
  const rank = FINDING_SEVERITY_VALUES.indexOf(severity);
  // An unknown severity sorts as the MOST serious, not the least: a finding whose level this
  // build does not recognise must not sink to the bottom of the list unseen. Fail closed.
  return rank === -1 ? FINDING_SEVERITY_VALUES.length : rank;
}

/** Bars filled, out of five. The count is the second channel after the word. */
const FILLED: Record<Severity, number> = {
  info: 1,
  low: 2,
  medium: 3,
  high: 4,
  critical: 5,
};

export function SeverityBadge({ severity, t }: { severity: Severity; t: Translate }) {
  const filled = FILLED[severity] ?? FINDING_SEVERITY_VALUES.length;
  return (
    <span className="severity" data-severity={severity}>
      {/* Five bars, `filled` of them solid. Shape before colour, and it prints. */}
      <span className="severity__bars" aria-hidden="true">
        {FINDING_SEVERITY_VALUES.map((_, index) => (
          <span className="severity__bar" data-on={index < filled ? "true" : "false"} key={index} />
        ))}
      </span>
      <span className="severity__word">{t(`audit.severity.${severity}`)}</span>
    </span>
  );
}

/**
 * A finding's resolution state.
 *
 * `resolved`, `dismissed` and `false_positive` require a `review_record_id` in the schema's own
 * `allOf`, so this takes the record id and renders a closed state **only** when one is present.
 * A finding shown as closed without the proof that a human decided would be the surface
 * asserting something the contract refuses to assert — and "an agent never closes its own
 * finding" is the sentence in `finding.json` that this enforces on screen.
 */
export function StatusBadge({
  status,
  reviewRecordId,
  t,
}: {
  status: FindingStatus;
  reviewRecordId: string | undefined;
  t: Translate;
}) {
  const closed = status === "resolved" || status === "dismissed" || status === "false_positive";
  const provable = !closed || (typeof reviewRecordId === "string" && reviewRecordId.length > 0);

  if (!provable) {
    return (
      <span className="finding-status finding-status--unprovable" data-status={status}>
        {t("audit.status.unprovable")}
      </span>
    );
  }

  return (
    <span className="finding-status" data-status={status}>
      {t(`audit.status.${status}`)}
    </span>
  );
}
