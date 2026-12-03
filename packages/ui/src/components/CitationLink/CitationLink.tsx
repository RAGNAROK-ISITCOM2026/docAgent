"use client";

import type { Provenance } from "../../contracts.js";
import { useI18n } from "../../i18n/index.js";
import { uiMessageKeys as k } from "../../i18n/keys.js";
import { VisuallyHidden } from "../../a11y/index.js";
import { CitationIcon } from "../../icons/index.js";
import { formatDocumentRef, formatFullRef, formatLocator, isCitable } from "../../safety/index.js";

/** A citation is a <button>, never an <a href>.
 *
 *  The target comes from document-derived data, and an <a> would let a document
 *  choose a navigation target. The component emits the structured locator and
 *  the surface decides what to do with it - the document cannot drive an action. */

export interface CitationTarget {
  readonly document_id: string;
  readonly version_id: string;
  readonly page_number: number;
  readonly block_id: string;
}

export interface CitationLinkProps {
  readonly provenance: Provenance;
  readonly onSelect?: ((target: CitationTarget) => void) | undefined;
  /** Hides the document part when the surrounding card already states it. */
  readonly compact?: boolean | undefined;
  readonly className?: string | undefined;
}

export function CitationLink({ provenance, onSelect, compact, className }: CitationLinkProps) {
  const { t } = useI18n();

  // Provenance is part of the contract: an unverifiable citation is not rendered.
  if (!isCitable(provenance)) {
    return (
      <span className="dga-citation dga-citation--invalid">
        {t(k.evidence.provenanceMissing)}
      </span>
    );
  }

  const locator = formatLocator(provenance);
  const documentRef = formatDocumentRef(provenance);
  const accessibleName = `${t(k.citation.label)}: ${documentRef} ${locator}`;

  return (
    <button
      type="button"
      className={`dga-citation dga-focusable${className ? ` ${className}` : ""}`}
      data-print-ref={formatFullRef(provenance)}
      aria-label={accessibleName}
      disabled={onSelect === undefined}
      onClick={
        onSelect === undefined
          ? undefined
          : () => {
              onSelect({
                document_id: provenance.document_id,
                version_id: provenance.version_id,
                page_number: provenance.page_number,
                block_id: provenance.block_id,
              });
            }
      }
    >
      <CitationIcon className="dga-icon" />
      {compact === true ? null : <span className="dga-ref">{documentRef}</span>}
      <span className="dga-ref dga-citation__locator">{locator}</span>
      <VisuallyHidden>{t(k.citation.openHint)}</VisuallyHidden>
    </button>
  );
}
