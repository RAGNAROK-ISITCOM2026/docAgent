"use client";

import { CitationLink, type CitationTarget } from "@/components/ui";
import type { Provenance } from "@/lib/contracts";
import { translator } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";

/** One key per cited block, shared by the margin, the sources rail and the active state. */
export function citationKey(citation: Pick<Provenance, "version_id" | "page_number" | "block_id">) {
  return `${citation.version_id}:${citation.page_number}:${citation.block_id}`;
}

/**
 * Citations down to page and block. A chip is a navigation target and nothing else: selecting
 * one moves the view, it never triggers an action and never opens an external URL.
 *
 * `CitationLink` refuses to render an incomplete provenance, which is the behaviour we want: a
 * claim whose source cannot be verified must not look cited.
 */
export function Citations({
  citations,
  locale,
  onSelect,
  activeKey,
}: {
  citations: readonly Provenance[];
  locale: Locale;
  onSelect: (target: CitationTarget) => void;
  activeKey?: string | null;
}) {
  const t = translator(locale);

  if (citations.length === 0) {
    return <p className="review-cites__none">{t("review.section.noCitations")}</p>;
  }

  return (
    <ul className="review-cites" aria-label={t("review.section.citations")}>
      {citations.map((citation) => {
        const key = citationKey(citation);
        return (
          <li
            key={key}
            // Page and block survive printing, where a chip's affordance does not.
            className="citation-print"
            data-page={String(citation.page_number)}
            data-block={citation.block_id}
          >
            <CitationLink
              provenance={citation}
              onSelect={onSelect}
              compact
              className={key === activeKey ? "review-cite review-cite--active" : "review-cite"}
            />
          </li>
        );
      })}
    </ul>
  );
}
