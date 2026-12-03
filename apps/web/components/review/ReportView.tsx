"use client";

import { useState } from "react";
import { SectionStatusBadge, type CitationTarget } from "@/components/ui";
import { Citations } from "./Citations";
import { SectionDiff } from "./SectionDiff";
import { DocumentText } from "@/components/DocumentText";
import { useCitationTarget } from "@/hooks/use-citation-target";
import type { Report, ReportSection } from "@/lib/contracts";
import { asMessageKey } from "@/lib/sanitize";
import { formatDateTime } from "@/lib/format";
import { translator } from "@/lib/i18n/client";
import type { Direction, Locale } from "@/lib/i18n/config";

function Section({
  section,
  locale,
  dir,
  onSelectCitation,
}: {
  section: ReportSection;
  locale: Locale;
  dir: Direction;
  onSelectCitation: (target: CitationTarget) => void;
}) {
  const t = translator(locale);
  const titleKey = asMessageKey(section.title_key);
  const bodyKey = asMessageKey(section.body_key);
  const heading = titleKey ? t(titleKey) : section.section_id;

  // An unsupported section is rendered AS A GAP: outlined, labelled, never collapsed and never
  // filled with generated prose. `body` is not rendered here even if the API sent one — the
  // absence of evidence is the finding, and prose beside it would read as a confident claim.
  if (section.status === "unsupported") {
    return (
      <section className="gap stack-tight" aria-labelledby={`section-${section.section_id}`}>
        <div className="section-head">
          <h3 id={`section-${section.section_id}`}>{heading}</h3>
          <SectionStatusBadge status={section.status} />
        </div>
        <p>
          <strong>{t("review.section.unsupported.title")}</strong>
        </p>
        <p>{bodyKey ? t(bodyKey) : t("review.section.unsupported.body")}</p>
      </section>
    );
  }

  return (
    <section className="panel stack-tight" aria-labelledby={`section-${section.section_id}`}>
      <div className="section-head">
        <h3 id={`section-${section.section_id}`}>{heading}</h3>
        <SectionStatusBadge status={section.status} citationCount={section.citations.length} />
      </div>

      {bodyKey ? <p>{t(bodyKey)}</p> : null}
      {/* Model output and document text go through the one sanitizing renderer. */}
      <DocumentText value={section.body} fallbackDir={dir} />

      <h4 className="meta-label">{t("review.section.citations")}</h4>
      <Citations citations={section.citations} locale={locale} onSelect={onSelectCitation} />
    </section>
  );
}

export function ReportView({
  report,
  baseline,
  locale,
  dir,
}: {
  report: Report;
  baseline: Report | null;
  locale: Locale;
  dir: Direction;
}) {
  const t = translator(locale);
  const { select } = useCitationTarget();
  const [decisions, setDecisions] = useState<Record<string, "accepted" | "rejected">>({});
  const decided = Object.keys(decisions).length;

  return (
    <div className="stack">
      <section className="stack-tight">
        <div className="section-head">
          <h2>{t("review.report.title")}</h2>
        </div>
        <dl className="meta-row">
          <div className="meta-item">
            <dt className="meta-label">{t("review.report.generated")}</dt>
            <dd className="meta-value">{formatDateTime(locale, report.generated_at)}</dd>
          </div>
          {report.adapted && report.adapted.length > 0 ? (
            <div className="meta-item">
              <dt className="meta-label">{t("review.report.adapted")}</dt>
              <dd className="meta-value row">
                {report.adapted.map((id) => (
                  <code key={id}>{id}</code>
                ))}
              </dd>
            </div>
          ) : null}
        </dl>
      </section>

      {report.sections.map((section) => (
        <Section
          key={section.section_id}
          section={section}
          locale={locale}
          dir={dir}
          onSelectCitation={select}
        />
      ))}

      <SectionDiff
        current={report}
        baseline={baseline}
        locale={locale}
        onDecide={(sectionId, decision) =>
          setDecisions((current) => ({ ...current, [sectionId]: decision }))
        }
      />

      {/* Per-block choices are local until a patch contract exists to submit them against. */}
      <p className="muted" aria-live="polite">
        {decided > 0 ? t("review.diff.pending", { count: decided }) : null}
      </p>
    </div>
  );
}
