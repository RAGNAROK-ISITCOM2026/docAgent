"use client";

import { useMemo, useState } from "react";
import { SectionDiff } from "@/components/review/SectionDiff";
import { translator } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";
import type { Report } from "@/lib/contracts";

/**
 * The Editor's working area: a per-block diff with an accept/reject decision per section, and an
 * honest account of what happens to those decisions.
 *
 * What happens to them is **nothing**, and that is the whole design of this component.
 * `packages/contracts` publishes no patch schema, so there is no shape to submit a per-block
 * decision against and no endpoint to submit it to. Two ways to handle that:
 *
 *  1. Offer a submit button that posts somewhere plausible.
 *  2. Build the decision surface, keep the state, and state plainly that nothing is recorded.
 *
 * This is (2), for the reason the predecessor of this surface wrote down and the lead endorsed:
 * *a control that appeared to assign without recording it is worse than its absence.* A reviewer
 * who accepted thirty blocks and closed the tab would have lost thirty decisions while believing
 * they were saved — and the loss would be invisible, because nothing errored.
 *
 * So the decisions are explicitly **a reading aid for this session**: the tally is live, the
 * warning is permanent and above the fold, there is no submit control at all, and the component
 * names what would have to land in `packages/contracts` for one to exist.
 */

type Decision = "accepted" | "rejected";

export function PatchWorkbench({
  current,
  baseline,
  locale,
}: {
  current: Report;
  baseline: Report | null;
  locale: Locale;
}) {
  const t = translator(locale);
  const [decisions, setDecisions] = useState<ReadonlyMap<string, Decision>>(new Map());

  const tally = useMemo(() => {
    let accepted = 0;
    let rejected = 0;
    for (const decision of decisions.values()) {
      if (decision === "accepted") accepted += 1;
      else rejected += 1;
    }
    return { accepted, rejected, decided: decisions.size };
  }, [decisions]);

  // Re-deciding a section replaces its decision rather than adding one: a reviewer who changes
  // their mind holds one opinion, not two.
  const decide = (sectionId: string, decision: Decision) => {
    setDecisions((previous) => {
      const next = new Map(previous);
      next.set(sectionId, decision);
      return next;
    });
  };

  const sectionCount = current.sections.length;

  return (
    <div className="stack-tight">
      {/* The disclosure sits ABOVE the diff, not under the fold beneath it: a reviewer has to
          read it before spending effort, not after. */}
      <div className="gap stack-tight" role="note">
        <div className="section-head">
          <h3>{t("editor.patch.unavailable.title")}</h3>
        </div>
        <p>{t("editor.patch.unavailable.body")}</p>
        <p className="muted">{t("editor.patch.unavailable.needed")}</p>
      </div>

      <SectionDiff current={current} baseline={baseline} locale={locale} onDecide={decide} />

      {/* A live tally, labelled as a session count and nothing more. `aria-live` because the
          numbers change in response to a click and a screen-reader user has to hear it. */}
      <div className="panel panel--sunken stack-tight" aria-live="polite">
        <h3>{t("editor.patch.tally.title")}</h3>
        <dl className="audit-counters">
          <div>
            <dt>{t("editor.patch.tally.accepted")}</dt>
            <dd>{String(tally.accepted)}</dd>
          </div>
          <div>
            <dt>{t("editor.patch.tally.rejected")}</dt>
            <dd>{String(tally.rejected)}</dd>
          </div>
          <div>
            <dt>{t("editor.patch.tally.undecided")}</dt>
            <dd>{String(Math.max(0, sectionCount - tally.decided))}</dd>
          </div>
        </dl>
        <p className="note note--warn">{t("editor.patch.tally.notRecorded")}</p>
      </div>
    </div>
  );
}
