import Link from "next/link";
import { CitationLink, SectionStatusBadge } from "@/components/ui";
import { RunCompletionRefresh } from "@/components/runs/RunProgressPanel";
import { Composer } from "./Composer";
import { ScopePicker } from "./ScopePicker";
import { asMessageKey } from "@/lib/sanitize";
import type { Report, Run } from "@/lib/contracts";
import type { Locale } from "@/lib/i18n/config";
import type { Translate } from "@/lib/i18n/client";

/**
 * The margin of the reader: what the agents did to the document beside the document itself.
 *
 * Three registers, in the order a reviewer needs them — what the system can do, what it did on
 * this document, and what it found — then the composer that starts the next run.
 *
 * It decides nothing. Every status is the contract's own enum rendered through the catalogue,
 * and the capability list names the agents the repository actually ships.
 */
const CAPABILITIES = [
  "analyse",
  "improve",
  "coherence",
  "structure",
  "exploit",
] as const;

export function Assistant({
  documentId,
  run,
  report,
  locale,
  t,
  canRun,
}: {
  documentId: string;
  run: Run | null;
  report: Report | null;
  locale: Locale;
  t: Translate;
  canRun: boolean;
}) {
  const sections = report?.sections ?? [];

  return (
    <aside className="aside-panel" aria-labelledby="assistant-title">
      {run === null ||
      run.state === "completed" ||
      run.state === "failed" ||
      run.state === "cancelled" ||
      run.state === "awaiting_review" ? null : (
        <RunCompletionRefresh runId={run.run_id} />
      )}
      <h2 className="aside-title" id="assistant-title">
        {t("assistant.title")}
      </h2>

      <section className="aside-section">
        <h3 className="aside-heading">{t("assistant.capabilities")}</h3>
        <ul className="activity activity--quiet">
          {CAPABILITIES.map((capability) => (
            <li key={capability}>
              <span className="activity-dot" aria-hidden="true" />
              <span className="activity-name">{t(`assistant.capability.${capability}`)}</span>
            </li>
          ))}
        </ul>
      </section>

      <section className="aside-section">
        <h3 className="aside-heading">{t("assistant.activity")}</h3>
        {run === null ? (
          <p className="muted">{t("assistant.activity.empty")}</p>
        ) : (
          <>
            <ul className="activity">
              <li data-state={run.state === "failed" ? "failed" : "done"}>
                <span className="activity-dot" aria-hidden="true" />
                <span>
                  <span className="activity-name">{t(`run.state.${run.state}`)}</span>
                  <br />
                  <span className="activity-state">
                    {t("run.toolCalls")}: {run.tool_calls_used ?? 0}
                  </span>
                </span>
              </li>
            </ul>
            <p>
              <Link className="dga-button press" href={`/runs/${run.run_id}`}>
                {t("run.title")}
              </Link>
            </p>
          </>
        )}
      </section>

      <section className="aside-section">
        <h3 className="aside-heading">{t("assistant.findings")}</h3>
        {sections.length === 0 && run?.state === "awaiting_review" ? (
          // The API withholds the report until a reviewer decides (`review_required`), so
          // `report` is null here. Saying "no report yet" with no way forward read as if the
          // question had been lost; the review is the next step, so it is offered.
          <>
            <p>{t("assistant.findings.awaitingReview")}</p>
            <p>
              <Link className="dga-button press" href={`/review/${run.run_id}`}>
                {t("run.openReview")}
              </Link>
            </p>
          </>
        ) : sections.length === 0 ? (
          <p className="muted">{t("assistant.findings.empty")}</p>
        ) : (
          <ul className="activity">
            {sections.map((section) => {
              const titleKey = asMessageKey(section.title_key);
              return (
                <li key={section.section_id}>
                  <span className="activity-dot" aria-hidden="true" />
                  <span className="stack-tight">
                    <span className="activity-name">
                      {titleKey ? t(titleKey) : section.section_id}
                    </span>
                    <SectionStatusBadge
                      status={section.status}
                      citationCount={section.citations.length}
                    />
                    {/* Where the finding can be checked. No handler on this surface, so
                        each is a reference to page and block rather than a jump. */}
                    {section.citations.length > 0 ? (
                      <span className="finding-cites">
                        {section.citations.map((citation, position) => (
                          <CitationLink
                            key={`${citation.page_number}-${citation.block_id}-${position}`}
                            provenance={citation}
                            compact
                          />
                        ))}
                      </span>
                    ) : null}
                  </span>
                </li>
              );
            })}
          </ul>
        )}
        {report !== null && run !== null ? (
          <p>
            <Link className="dga-button press" href={`/review/${run.run_id}`}>
              {t("run.openReview")}
            </Link>
          </p>
        ) : null}
      </section>

      {canRun ? (
        <section className="aside-section">
          {/* The blocks this report can address, as locators. Selecting one scopes the next
              request to it; the picker renders nothing when the document cites no block, so a
              quarantined or unextracted document shows no selection to make. It reads the
              citations the surface already has — there is no blocks endpoint in api-v1.yaml. */}
          <ScopePicker
            documentId={documentId}
            citations={sections.flatMap((section) => section.citations)}
            locale={locale}
          />
          <Composer documentId={documentId} locale={locale} />
        </section>
      ) : null}
    </aside>
  );
}
