"use client";

import { useCallback, useId, useRef } from "react";
import type { KeyboardEvent } from "react";

import { useI18n } from "../../i18n/index.js";
import { uiMessageKeys as k } from "../../i18n/keys.js";
import { VisuallyHidden } from "../../a11y/index.js";
import { MinusIcon, ModifiedIcon, PlusIcon, RingIcon } from "../../icons/index.js";
import { redactSecrets, shortId } from "../../safety/index.js";

/** Block-level before/after for human review.
 *
 *  Change direction is carried by a glyph and a word as well as colour, so the
 *  diff is readable in greyscale and in print. Both sides are untrusted document
 *  text: isolated, escaped, never markup. Arrow up/down keys walk the changed
 *  rows, so a reviewer never has to tab through unchanged content. */

export type DiffChange = "added" | "removed" | "modified" | "unchanged";

export interface DiffBlock {
  readonly block_id: string;
  readonly change: DiffChange;
  /** Omitted for `added`. */
  readonly before?: string | undefined;
  /** Omitted for `removed`. */
  readonly after?: string | undefined;
}

export interface DiffViewProps {
  readonly blocks: readonly DiffBlock[];
  readonly onAcceptBlock?: ((blockId: string) => void) | undefined;
  readonly onRejectBlock?: ((blockId: string) => void) | undefined;
  readonly className?: string | undefined;
}

const CHANGE_META: Record<DiffChange, { readonly labelKey: string; readonly marker: string }> = {
  added: { labelKey: k.diff.changeAdded, marker: "+" },
  removed: { labelKey: k.diff.changeRemoved, marker: "−" },
  modified: { labelKey: k.diff.changeModified, marker: "±" },
  unchanged: { labelKey: k.diff.changeUnchanged, marker: "=" },
};

function ChangeIcon({ change }: { readonly change: DiffChange }) {
  if (change === "added") return <PlusIcon className="dga-icon" />;
  if (change === "removed") return <MinusIcon className="dga-icon" />;
  if (change === "modified") return <ModifiedIcon className="dga-icon" />;
  return <RingIcon className="dga-icon" />;
}

/** One untrusted side of the comparison. */
function Side({ labelKey, text }: { readonly labelKey: string; readonly text: string }) {
  const { t } = useI18n();
  const { text: safe, redacted } = redactSecrets(text);
  return (
    <div className="dga-diff-side">
      <span className="dga-diff-side__label">{t(labelKey)}</span>
      <bdi className="dga-untrusted-text" dir="auto">{safe}</bdi>
      {redacted ? <span className="dga-help">{t(k.evidence.redacted)}</span> : null}
    </div>
  );
}

export function DiffView({
  blocks,
  onAcceptBlock,
  onRejectBlock,
  className,
}: DiffViewProps) {
  const { t } = useI18n();
  const headingId = useId();
  const listRef = useRef<HTMLOListElement>(null);

  // Arrow keys move between changed rows; physical left/right are deliberately
  // not bound, because their meaning flips under RTL.
  const onKeyDown = useCallback((event: KeyboardEvent<HTMLOListElement>) => {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    const rows = listRef.current?.querySelectorAll<HTMLLIElement>('li[data-changed="true"]');
    if (rows === undefined || rows.length === 0) return;
    const current = Array.from(rows).findIndex((row) => row.contains(event.target as Node));
    const step = event.key === "ArrowDown" ? 1 : -1;
    const next = rows[Math.min(Math.max(current + step, 0), rows.length - 1)];
    if (next !== undefined) {
      event.preventDefault();
      next.focus();
    }
  }, []);

  if (blocks.length === 0) {
    return <p className="dga-help">{t(k.diff.empty)}</p>;
  }

  return (
    <section className={`dga-diff${className ? ` ${className}` : ""}`} aria-labelledby={headingId}>
      <h3 className="dga-diff__heading" id={headingId}>{t(k.diff.heading)}</h3>
      <p className="dga-help dga-print-hide">{t(k.diff.navHint)}</p>

      <ol className="dga-diff__list" ref={listRef} onKeyDown={onKeyDown}>
        {blocks.map((block) => {
          const meta = CHANGE_META[block.change];
          const changed = block.change !== "unchanged";
          return (
            <li
              key={block.block_id}
              className={`dga-diff-row dga-diff-row--${block.change}`}
              data-changed={changed ? "true" : "false"}
              data-change={block.change}
              tabIndex={changed ? 0 : -1}
            >
              <div className="dga-diff-row__gutter">
                {/* Glyph, literal marker and word: three non-colour carriers. */}
                <ChangeIcon change={block.change} />
                <span aria-hidden="true" className="dga-diff-row__marker">{meta.marker}</span>
                <span className="dga-diff-row__change">{t(meta.labelKey)}</span>
                <span className="dga-ref">{`b:${shortId(block.block_id)}`}</span>
              </div>

              <div className="dga-diff-row__body">
                {block.before === undefined ? null : (
                  <Side labelKey={k.diff.before} text={block.before} />
                )}
                {block.after === undefined ? null : (
                  <Side labelKey={k.diff.after} text={block.after} />
                )}
              </div>

              {changed && (onAcceptBlock !== undefined || onRejectBlock !== undefined) ? (
                <div className="dga-diff-row__actions dga-print-hide">
                  {onAcceptBlock === undefined ? null : (
                    <button
                      type="button"
                      className="dga-button dga-button--primary"
                      onClick={() => onAcceptBlock(block.block_id)}
                    >
                      {t(k.diff.accept)}
                      <VisuallyHidden>{` b:${shortId(block.block_id)}`}</VisuallyHidden>
                    </button>
                  )}
                  {onRejectBlock === undefined ? null : (
                    <button
                      type="button"
                      className="dga-button dga-button--danger"
                      onClick={() => onRejectBlock(block.block_id)}
                    >
                      {t(k.diff.reject)}
                      <VisuallyHidden>{` b:${shortId(block.block_id)}`}</VisuallyHidden>
                    </button>
                  )}
                </div>
              ) : null}
            </li>
          );
        })}
      </ol>
    </section>
  );
}
