"use client";

import { useReducedMotion } from "@/hooks/use-reduced-motion";
import { DocumentText } from "@/components/DocumentText";
import { asDisplayText } from "@/lib/sanitize";
import { translator } from "@/lib/i18n/client";
import type { Direction, Locale } from "@/lib/i18n/config";
import {
  asBlockScope,
  isSameScope,
  revealBlock,
  selectBlockScope,
  useBlockScope,
} from "./blockScope";

/**
 * A block of the document, selectable as the scope of the next request.
 *
 * The control is the wrapper, not the paragraph: `DocumentText` stays the one component that
 * renders document-derived text and keeps producing "no markup, no link target, and no
 * attribute that could become an action". Everything interactive sits outside it.
 *
 * The accessible name is the **locator**, never the passage. A `role="button"` whose name came
 * from its content would let a document name a control, and a screen-reader user would hear a
 * paragraph where a control's purpose belongs. So `aria-label` is `reader.scope.select` with the
 * page and block interpolated, and the text inside stays readable in browse mode.
 *
 * The wrapper also carries the citation target id, so `useCitationTarget` and `revealBlock`
 * land on the control rather than on a paragraph nobody can act on.
 *
 * Two refusals worth naming:
 *   - a block whose provenance is not a valid locator (`asBlockScope` → null) renders as plain
 *     text with no affordance, because a selection that cannot be sent must not be offered;
 *   - a block with no renderable text renders nothing at all, rather than an empty control.
 */
export function SelectableBlock({
  documentId,
  provenance,
  value,
  language,
  fallbackDir,
  locale,
}: {
  documentId: string;
  provenance: unknown;
  value: unknown;
  language?: string | null;
  fallbackDir: Direction;
  locale: Locale;
}) {
  const t = translator(locale);
  const reducedMotion = useReducedMotion();
  const selected = useBlockScope(documentId);
  const block = asBlockScope(provenance);

  // `DocumentText` renders null for empty text; an empty control is worse than no control.
  if (asDisplayText(value).length === 0) return null;

  const text = (
    <DocumentText value={value} language={language ?? null} fallbackDir={fallbackDir} />
  );
  if (block === null) return text;

  const pressed = isSameScope(selected, block);

  function toggle() {
    // A reader highlighting a passage with the mouse is reading, not selecting a scope.
    const live = typeof window === "undefined" ? null : window.getSelection();
    if (live !== null && !live.isCollapsed) return;
    const next = pressed ? null : block;
    selectBlockScope(documentId, next);
    if (next !== null) revealBlock(next, reducedMotion);
  }

  return (
    <div
      id={`block-${block.page_number}-${block.block_id}`}
      className="doc-block-select"
      role="button"
      tabIndex={0}
      aria-pressed={pressed}
      aria-label={t("reader.scope.select", {
        page: String(block.page_number),
        block: block.block_id,
      })}
      data-page={String(block.page_number)}
      data-block={block.block_id}
      onClick={toggle}
      onKeyDown={(event) => {
        // Enter and Space, the two keys a button answers to. Space is prevented so the page
        // does not scroll out from under the block the reader just chose.
        if (event.key !== "Enter" && event.key !== " ") return;
        event.preventDefault();
        toggle();
      }}
    >
      {text}
    </div>
  );
}
