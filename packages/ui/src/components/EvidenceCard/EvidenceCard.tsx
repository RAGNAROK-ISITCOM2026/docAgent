"use client";

import type { ReactNode } from "react";

import type { Provenance } from "../../contracts.js";
import { useI18n } from "../../i18n/index.js";
import { uiMessageKeys as k } from "../../i18n/keys.js";
import { VisuallyHidden } from "../../a11y/index.js";
import { CitationLink } from "../CitationLink/CitationLink.js";
import type { CitationTarget } from "../CitationLink/CitationLink.js";
import {
  formatDocumentRef,
  formatLocator,
  formatSourceHash,
  isCitable,
  redactSecrets,
} from "../../safety/index.js";

/** A cited passage.
 *
 *  The passage is untrusted document content: it is rendered as text inside a
 *  <bdi> (so an Arabic or mixed-script passage cannot reorder the chrome around
 *  it), it is never parsed as markup, and it is masked for key- and email-shaped
 *  runs before display. The header shows a document *reference* - document_id,
 *  version_id, page, block - never a filename. */

export interface EvidenceCardProps {
  readonly provenance: Provenance;
  /** Verbatim passage from the Evidence Pack. Treated as data, never markup. */
  readonly passage: string;
  /** Retrieval score, 0-1. Formatted by the consumer's locale layer if supplied. */
  readonly score?: number | undefined;
  readonly scoreLabel?: string | undefined;
  readonly onCitationSelect?: ((target: CitationTarget) => void) | undefined;
  /** Surface-provided extras (a severity badge, a status badge). */
  readonly children?: ReactNode;
  readonly className?: string | undefined;
}

export function EvidenceCard({
  provenance,
  passage,
  score,
  scoreLabel,
  onCitationSelect,
  children,
  className,
}: EvidenceCardProps) {
  const { t } = useI18n();

  if (!isCitable(provenance)) {
    return (
      <article className="dga-surface dga-evidence-card dga-evidence-card--invalid">
        <p className="dga-error-text">{t(k.evidence.provenanceMissing)}</p>
      </article>
    );
  }

  const { text, redacted } = redactSecrets(passage);
  const documentRef = formatDocumentRef(provenance);
  const locator = formatLocator(provenance);

  return (
    <article
      className={`dga-surface dga-evidence-card${className ? ` ${className}` : ""}`}
      aria-label={`${t(k.evidence.heading)} ${documentRef} ${locator}`}
    >
      <header className="dga-evidence-card__head">
        <span className="dga-ref">
          <VisuallyHidden>{`${t(k.evidence.documentRef)}: `}</VisuallyHidden>
          {documentRef}
        </span>
        <span className="dga-ref">
          <VisuallyHidden>{`${t(k.evidence.pageBlock)}: `}</VisuallyHidden>
          {locator}
        </span>
        {score === undefined ? null : (
          <span className="dga-ref dga-evidence-card__score">
            <VisuallyHidden>{`${t(k.evidence.score)}: `}</VisuallyHidden>
            {scoreLabel ?? score.toFixed(2)}
          </span>
        )}
        {children}
      </header>

      {/* <bdi> isolates untrusted bidirectional text from the surrounding UI. */}
      <blockquote className="dga-evidence-card__passage">
        <bdi className="dga-untrusted-text" dir="auto">{text}</bdi>
      </blockquote>

      {redacted ? (
        <p className="dga-help dga-evidence-card__redacted">{t(k.evidence.redacted)}</p>
      ) : null}

      <footer className="dga-evidence-card__foot">
        <span className="dga-ref">
          <VisuallyHidden>{`${t(k.evidence.sourceHash)}: `}</VisuallyHidden>
          {formatSourceHash(provenance.source_hash)}
        </span>
        <CitationLink provenance={provenance} onSelect={onCitationSelect} compact />
      </footer>
    </article>
  );
}
