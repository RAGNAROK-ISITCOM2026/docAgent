"use client";

import { DiffView, type DiffBlock, type DiffChange } from "@/components/ui";
import type { Report, ReportSection } from "@/lib/contracts";
import { asDisplayText } from "@/lib/sanitize";
import { translator } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";

function classify(before: string, after: string): DiffChange {
  if (before.length === 0 && after.length > 0) return "added";
  if (before.length > 0 && after.length === 0) return "removed";
  return before === after ? "unchanged" : "modified";
}

/**
 * Block-level diff between this run's report and a baseline run's, matched on `section_id`.
 * Both sides come from GET /reports/{run_id}, so the comparison is two authorised reads and
 * nothing is reconstructed in the browser.
 *
 * The original stays viewable: a section present in the baseline and absent here is rendered
 * as a removal rather than quietly dropping out of the list.
 */
export function SectionDiff({
  current,
  baseline,
  locale,
  onDecide,
}: {
  current: Report;
  baseline: Report | null;
  locale: Locale;
  onDecide: (sectionId: string, decision: "accepted" | "rejected") => void;
}) {
  const t = translator(locale);

  if (baseline === null) {
    return (
      <section className="review-diff">
        <div className="section-head">
          <h3>{t("review.diff.title")}</h3>
        </div>
        <div className="review-diff__none">
          <p className="review-diff__none-title">{t("review.diff.none.title")}</p>
          <p className="muted">{t("review.diff.none.body")}</p>
        </div>
      </section>
    );
  }

  const baselineById = new Map<string, ReportSection>(
    baseline.sections.map((section) => [section.section_id, section]),
  );
  const currentById = new Map<string, ReportSection>(
    current.sections.map((section) => [section.section_id, section]),
  );
  const ids = [
    ...current.sections.map((section) => section.section_id),
    ...baseline.sections
      .map((section) => section.section_id)
      .filter((id) => !currentById.has(id)),
  ];

  const blocks: DiffBlock[] = ids.map((id) => {
    // Both sides go through the same sanitizer: a diff pane is still a content surface.
    const before = asDisplayText(baselineById.get(id)?.body ?? "");
    const after = asDisplayText(currentById.get(id)?.body ?? "");
    const change = classify(before, after);
    return {
      block_id: id,
      change,
      ...(change === "added" ? {} : { before }),
      ...(change === "removed" ? {} : { after }),
    };
  });

  return (
    <section className="review-diff">
      <div className="section-head">
        <h3>{t("review.diff.title")}</h3>
      </div>
      <DiffView
        blocks={blocks}
        onAcceptBlock={(blockId: string) => onDecide(blockId, "accepted")}
        onRejectBlock={(blockId: string) => onDecide(blockId, "rejected")}
      />
    </section>
  );
}
