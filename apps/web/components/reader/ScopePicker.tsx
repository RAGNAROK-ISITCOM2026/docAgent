"use client";

import { useReducedMotion } from "@/hooks/use-reduced-motion";
import { translator } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";
import {
  isSameScope,
  revealBlock,
  scopableBlocks,
  selectBlockScope,
  useBlockScope,
  type BlockScope,
} from "./blockScope";

/**
 * Choosing which block the next request is about, from the margin.
 *
 * Each block is a toggle button carrying its own *locator* as its label — `p.4 / b-12` — and
 * nothing of what the block says. That is the point: the picker is a list of references, so no
 * part of the document can reach the composer through it. The document column's own blocks are
 * selectable too (`SelectableBlock`) and write to the same store; this list is what makes the
 * selection reachable without a pointer and without a scroll.
 *
 * It renders nothing when no block is addressable. A document still in quarantine, or one whose
 * extraction found nothing, cites no block — and an empty list of chips under a heading would
 * be an affordance promising a selection that cannot be made.
 */
export function ScopePicker({
  documentId,
  citations,
  locale,
}: {
  documentId: string;
  citations: readonly unknown[];
  locale: Locale;
}) {
  const t = translator(locale);
  const reducedMotion = useReducedMotion();
  const selected = useBlockScope(documentId);
  const blocks = scopableBlocks(citations);

  if (blocks.length === 0) return null;

  function toggle(block: BlockScope) {
    const next = isSameScope(selected, block) ? null : block;
    selectBlockScope(documentId, next);
    if (next !== null) revealBlock(next, reducedMotion);
  }

  return (
    <div className="scope">
      <span className="dga-field-label" id="scope-picker-label">
        {t("reader.scope.title")}
      </span>
      {/* A list, so a screen reader announces how many blocks there are before the first one. */}
      <ul className="scope-list" aria-labelledby="scope-picker-label">
        {blocks.map((block) => {
          const ref = t("reader.scope.ref", {
            page: String(block.page_number),
            block: block.block_id,
          });
          const pressed = isSameScope(selected, block);
          return (
            <li key={`${block.page_number}:${block.block_id}`}>
              <button
                type="button"
                className="chip-link scope-chip dga-focusable"
                aria-pressed={pressed}
                aria-label={t("reader.scope.select", {
                  page: String(block.page_number),
                  block: block.block_id,
                })}
                onClick={() => toggle(block)}
              >
                {/* The id is document-derived. It passed the locator alphabet, so it carries no
                    bidi control, but it is still isolated: a latin id inside an Arabic chip
                    must not reorder the page number beside it. */}
                <bdi>{ref}</bdi>
              </button>
            </li>
          );
        })}
      </ul>
      <p className="dga-help">{t("reader.scope.help")}</p>
    </div>
  );
}
