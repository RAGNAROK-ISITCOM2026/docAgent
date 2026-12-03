"use client";

import { useState, type CSSProperties, type ReactNode } from "react";
import { CitationLink, SectionStatusBadge, type CitationTarget } from "@/components/ui";
import { Citations, citationKey } from "./Citations";
import { SectionDiff } from "./SectionDiff";
import { DocumentText } from "@/components/DocumentText";
import { useCitationTarget } from "@/hooks/use-citation-target";
import type { Provenance, Report, ReportSection } from "@/lib/contracts";
import { asMessageKey } from "@/lib/sanitize";
import { formatDateTime, shortHash } from "@/lib/format";
import { translator } from "@/lib/i18n/client";
import type { Direction, Locale } from "@/lib/i18n/config";

type Status = ReportSection["status"];

// Fail closed, as SectionStatusBadge does: a status this build does not know is drawn as a gap.
function resolveStatus(status: unknown): Status {
  return status === "supported" || status === "partial" ? status : "unsupported";
}

const stagger = (i: number, delay?: string) =>
  ({ "--i": i, ...(delay ? { "--d": delay } : {}) }) as CSSProperties;

function StatusGlyph({ status }: { status: Status }) {
  if (status === "supported") {
    return (
      <svg viewBox="0 0 16 16" aria-hidden="true" className="review-glyph">
        <path d="M3.5 8.5l3 3 6-7" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    );
  }
  if (status === "partial") {
    return (
      <svg viewBox="0 0 16 16" aria-hidden="true" className="review-glyph">
        <circle cx="8" cy="8" r="5.5" fill="none" stroke="currentColor" strokeWidth="1.5" />
        <path d="M8 2.5a5.5 5.5 0 0 1 0 11z" fill="currentColor" />
      </svg>
    );
  }
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true" className="review-glyph">
      <path d="M4.5 4.5l7 7M11.5 4.5l-7 7" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" />
    </svg>
  );
}

function headingOf(section: ReportSection, t: ReturnType<typeof translator>) {
  const titleKey = asMessageKey(section.title_key);
  return titleKey ? t(titleKey) : section.section_id;
}

function Section({
  section,
  index,
  locale,
  dir,
  activeKey,
  onSelectCitation,
}: {
  section: ReportSection;
  index: number;
  locale: Locale;
  dir: Direction;
  activeKey: string | null;
  onSelectCitation: (target: CitationTarget) => void;
}) {
  const t = translator(locale);
  const bodyKey = asMessageKey(section.body_key);
  const heading = headingOf(section, t);
  const headingId = `section-${section.section_id}`;
  const number = <span className="review-section__num">{`§${index + 1}`}</span>;

  // An unsupported section is rendered AS A GAP: outlined, labelled, never collapsed and never
  // filled with generated prose. `body` is not rendered here even if the API sent one — the
  // absence of evidence is the finding, and prose beside it would read as a confident claim.
  // A status this build does not know takes the same branch (fail closed).
  if (section.status === "unsupported" || resolveStatus(section.status) === "unsupported") {
    return (
      <section className="gap review-gap" aria-labelledby={headingId}>
        <p className="review-gap__label">
          <SectionStatusBadge status={section.status} />
          <strong>{t("review.section.unsupported.title")}</strong>
        </p>
        <h3 id={headingId} className="review-section__title">{number}{heading}</h3>
        <p className="review-gap__body">
          {bodyKey ? t(bodyKey) : t("review.section.unsupported.body")}
        </p>
      </section>
    );
  }

  const isMarked = section.citations.some((citation) => citationKey(citation) === activeKey);

  return (
    <section className="review-section" aria-labelledby={headingId}>
      <h3 id={headingId} className="review-section__title">{number}{heading}</h3>
      <div className="review-section__body">
        {bodyKey ? <p>{t(bodyKey)}</p> : null}
        {/* Model output and document text go through the one sanitizing renderer. Re-keyed on
            the active citation so the highlighter sweeps again on every selection. */}
        <div
          key={isMarked ? `marked-${activeKey}` : "plain"}
          className="review-passage"
          data-marked={isMarked ? "true" : undefined}
        >
          <DocumentText value={section.body} fallbackDir={dir} />
        </div>
      </div>
      <div className="review-margin">
        <SectionStatusBadge status={section.status} citationCount={section.citations.length} />
        <Citations
          citations={section.citations}
          locale={locale}
          onSelect={onSelectCitation}
          activeKey={activeKey}
        />
      </div>
    </section>
  );
}

function Outline({
  sections,
  locale,
  activeKey,
}: {
  sections: readonly ReportSection[];
  locale: Locale;
  activeKey: string | null;
}) {
  const t = translator(locale);
  return (
    <nav className="review-toc motion-rise" style={stagger(0)} aria-labelledby="review-toc-title">
      <h2 id="review-toc-title" className="review-toc__title">{t("review.report.title")}</h2>
      <div className="review-progress" aria-hidden="true">
        {sections.map((section, i) => (
          <span
            key={section.section_id}
            className="motion-grow-x"
            data-status={resolveStatus(section.status)}
            style={stagger(0, `${300 + i * 80}ms`)}
          />
        ))}
      </div>
      <ol className="review-toc__list">
        {sections.map((section, i) => {
          const status = resolveStatus(section.status);
          const isActive = section.citations.some((c) => citationKey(c) === activeKey);
          return (
            <li key={section.section_id}>
              <a
                className="review-toc__link"
                href={`#section-${encodeURIComponent(section.section_id)}`}
                data-active={isActive ? "true" : undefined}
              >
                <span className="review-toc__num">{`§${i + 1}`}</span>
                <span className="review-toc__name">{headingOf(section, t)}</span>
                <span className="review-toc__state" data-status={status}>
                  <StatusGlyph status={status} />
                  {t(`review.section.status.${status}`)}
                  {status === "unsupported"
                    ? null
                    : ` · ${t("ui.section_status.citation_count", { count: section.citations.length })}`}
                </span>
              </a>
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

type Source = { provenance: Provenance; key: string; sections: number[] };

function collectSources(sections: readonly ReportSection[]): Source[] {
  const byKey = new Map<string, Source>();
  sections.forEach((section, index) => {
    for (const provenance of section.citations) {
      const key = citationKey(provenance);
      const existing = byKey.get(key);
      if (existing === undefined) byKey.set(key, { provenance, key, sections: [index + 1] });
      else if (!existing.sections.includes(index + 1)) existing.sections.push(index + 1);
    }
  });
  return [...byKey.values()];
}

/**
 * The apparatus of every cited block. Each entry carries the id `useCitationTarget` scrolls to,
 * so selecting a citation in the margin lands here, beside the decision it informs. Only
 * references are shown: the report contract carries no passage text, and none is invented.
 */
function Sources({
  sections,
  locale,
  activeKey,
  onSelect,
}: {
  sections: readonly ReportSection[];
  locale: Locale;
  activeKey: string | null;
  onSelect: (target: CitationTarget) => void;
}) {
  const t = translator(locale);
  const sources = collectSources(sections);
  const usedIds = new Set<string>();

  return (
    <section className="review-sources" aria-labelledby="review-sources-title">
      <h2 id="review-sources-title" className="review-rail__title">{t("review.section.citations")}</h2>
      <p className="review-rail__lead">{t("ui.section_status.citation_count", { count: sources.length })}</p>
      {sources.length === 0 ? (
        <p className="review-rail__lead">{t("review.section.noCitations")}</p>
      ) : (
        <ol className="review-sources__list">
          {sources.map((source, i) => {
            const { provenance } = source;
            // Two documents may share a page and block id; only the first can own the anchor.
            const anchor = `block-${provenance.page_number}-${provenance.block_id}`;
            const ownsAnchor = !usedIds.has(anchor);
            usedIds.add(anchor);
            return (
              <li
                key={source.key}
                {...(ownsAnchor ? { id: anchor } : {})}
                tabIndex={-1}
                className="review-source motion-rise"
                style={stagger(i + 3)}
                data-active={source.key === activeKey ? "true" : undefined}
              >
                <div className="review-source__head">
                  <span className="review-source__num">{`S${i + 1}`}</span>
                  <CitationLink provenance={provenance} onSelect={onSelect} className="review-cite" />
                </div>
                <p className="review-source__meta">
                  {`${t("review.citation.hash")} ${shortHash(provenance.source_hash)} · ${source.sections.map((n) => `§${n}`).join(", ")}`}
                </p>
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}

function SheetHead({ report, locale }: { report: Report; locale: Locale }) {
  const t = translator(locale);
  return (
    <header className="review-sheet__head">
      <p className="review-sheet__meta">
        {`${t("review.report.generated")} ${formatDateTime(locale, report.generated_at)}`}
      </p>
      <h2 className="review-sheet__title">{t("review.report.title")}</h2>
      {report.adapted && report.adapted.length > 0 ? (
        <dl className="review-sheet__adapted">
          <dt>{t("review.report.adapted")}</dt>
          <dd>
            {report.adapted.map((id) => (
              <code key={id}>{id}</code>
            ))}
          </dd>
        </dl>
      ) : null}
    </header>
  );
}

export function ReportView({
  report,
  baseline,
  locale,
  dir,
  rail,
}: {
  report: Report;
  baseline: Report | null;
  locale: Locale;
  dir: Direction;
  /** The decision form, set under the sources it is decided on. */
  rail?: ReactNode;
}) {
  const t = translator(locale);
  const { target, select } = useCitationTarget();
  const activeKey = target === null ? null : citationKey(target);
  const [decisions, setDecisions] = useState<Record<string, "accepted" | "rejected">>({});
  const decided = Object.keys(decisions).length;

  return (
    <div className="review-layout">
      <Outline sections={report.sections} locale={locale} activeKey={activeKey} />

      <div className="review-center">
        {/* The sheet keeps the light palette in both themes: it is paper, and the citation and
            highlighter tokens are measured against paper. */}
        <article className="review-sheet motion-rise" style={stagger(1)} data-theme="light">
          <SheetHead report={report} locale={locale} />
          {report.sections.map((section, index) => (
            <Section
              key={section.section_id}
              section={section}
              index={index}
              locale={locale}
              dir={dir}
              activeKey={activeKey}
              onSelectCitation={select}
            />
          ))}
          <p className="review-sheet__foot">{t("app.ai.disclosure")}</p>
        </article>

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

      <aside className="review-rail motion-rise" style={stagger(2)} aria-labelledby="review-sources-title">
        <Sources sections={report.sections} locale={locale} activeKey={activeKey} onSelect={select} />
        {rail}
      </aside>
    </div>
  );
}
