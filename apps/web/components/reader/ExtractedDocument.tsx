"use client";

import { useCallback, useState } from "react";
import type { DocumentTextPage } from "@/lib/contracts";
import { translator } from "@/lib/i18n/client";
import { directionOf, type Locale } from "@/lib/i18n/config";
import { OriginalViewer } from "./OriginalViewer";
import { SelectableBlock } from "./SelectableBlock";

type View = "original" | "text";

/**
 * What extraction found, shown two ways: on the **original PDF** (the default — each block
 * drawn where it sits on its page), or as the **extracted text** (the reading view it replaced).
 * A toggle switches between them; when the original cannot be shown, the text view takes over
 * with a note saying why, and the toggle stays honest about it.
 *
 * Both views select blocks into the same `blockScope` store, so "ask about this block" works from
 * either. Block text stays untrusted in both: `SelectableBlock` → `DocumentText` here, the
 * sanitised tooltip in `OriginalPage`.
 */
export function ExtractedDocument({
  documentId,
  versionId,
  pages,
  locale,
}: {
  documentId: string;
  versionId: string;
  pages: readonly DocumentTextPage[];
  locale: Locale;
}) {
  const t = translator(locale);
  const [view, setView] = useState<View>("original");
  const [unavailableKey, setUnavailableKey] = useState<string | null>(null);
  const onUnavailable = useCallback((key: string) => {
    setUnavailableKey(key);
    setView("text");
  }, []);

  return (
    <div className="extract-view">
      <div className="extract-view__switch" role="group" aria-label={t("reader.view.label")}>
        {(["original", "text"] as const).map((value) => (
          <button
            key={value}
            type="button"
            className="extract-view__option"
            aria-pressed={view === value}
            disabled={value === "original" && unavailableKey !== null}
            onClick={() => setView(value)}
          >
            {t(`reader.view.${value}`)}
          </button>
        ))}
      </div>

      {unavailableKey === null ? null : (
        <p className="notice extract-view__note" role="status">
          {t(unavailableKey)}
        </p>
      )}

      {view === "original" ? (
        <OriginalViewer
          documentId={documentId}
          versionId={versionId}
          pages={pages}
          locale={locale}
          onUnavailable={onUnavailable}
        />
      ) : (
        <TextPages documentId={documentId} pages={pages} locale={locale} />
      )}
    </div>
  );
}

/** The extracted-text reading view, as the document page rendered it before the viewer. */
export function TextPages({
  documentId,
  pages,
  locale,
}: {
  documentId: string;
  pages: readonly DocumentTextPage[];
  locale: Locale;
}) {
  const t = translator(locale);
  const dir = directionOf(locale);
  return (
    <>
      {pages.map((page) => (
        <section className="paper-section" key={`page-${page.page_number}`}>
          <div className="paper-body">
            {page.needs_review ? <p className="notice">{t("workspace.list.needsReview")}</p> : null}
            {/* Selectable: a block becomes the scope of the next question, by locator only. */}
            {page.blocks.map((block) => (
              <SelectableBlock
                key={block.block_id}
                documentId={documentId}
                provenance={{ page_number: page.page_number, block_id: block.block_id }}
                value={block.text}
                language={block.language ?? null}
                fallbackDir={dir}
                locale={locale}
              />
            ))}
          </div>
          <div className="apparatus">
            <span className="apparatus-ref" aria-hidden="true">
              p.{page.page_number}
            </span>
          </div>
        </section>
      ))}
    </>
  );
}
