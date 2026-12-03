import { asDisplayText } from "@/lib/sanitize";
import { directionOfLanguage, type Direction } from "@/lib/i18n/config";

/**
 * The only component that renders document-derived or model-derived text.
 *
 * Three layers, because each catches what the others cannot:
 *   - React escapes, so nothing becomes markup;
 *   - `asDisplayText` removes bidi overrides and invisibles, so the passage cannot reorder
 *     itself or hide characters, and caps the length;
 *   - `<bdi class="dga-untrusted-text">` is the design system's isolation contract
 *     (`unicode-bidi: isolate` in its base.css), so a mixed-script passage cannot reorder the
 *     chrome around it.
 *
 * It produces no markup, no link target, and no attribute that could become an action.
 *
 * Direction comes from the block's own language when the IR supplies one — that is what keeps a
 * bilingual document readable: the interface stays in the interface locale while each block
 * keeps its own direction. `dir="auto"` is not used when a language is known, because letting
 * the first strong character decide is strictly less information than the IR already has.
 */
export function DocumentText({
  value,
  language,
  fallbackDir,
  blockId,
  pageNumber,
}: {
  value: unknown;
  language?: string | null;
  fallbackDir: Direction;
  blockId?: string;
  pageNumber?: number;
}) {
  const text = asDisplayText(value);
  if (text.length === 0) return null;

  const dir = language ? directionOfLanguage(language) : fallbackDir;
  // The id is the citation target: useCitationTarget scrolls and focuses by exactly this name.
  const id =
    blockId !== undefined && pageNumber !== undefined
      ? `block-${pageNumber}-${blockId}`
      : undefined;

  return (
    <p {...(id ? { id } : {})} className="doc-block" tabIndex={-1}>
      <bdi className="dga-untrusted-text" dir={dir} {...(language ? { lang: language } : {})}>
        {text}
      </bdi>
    </p>
  );
}
