import { useId } from "react";

import type { Provenance } from "../../contracts.js";
import { useI18n } from "../../i18n/index.js";
import { uiMessageKeys as k } from "../../i18n/keys.js";
import { VisuallyHidden } from "../../a11y/index.js";
import { ShieldIcon } from "../../icons/index.js";
import { formatDocumentRef } from "../../safety/index.js";

/** Fail-closed notice: the document is held and not readable.
 *
 *  The reason is an enum, not a message from the scanner, so no scanner output
 *  or filename reaches the UI. It names the document by reference only. */

export type QuarantineReason =
  | "scan_pending"
  | "scanner_unavailable"
  | "infected"
  | "unknown_sensitivity"
  | "encryption_unverified";

const REASON_KEYS: Record<QuarantineReason, string> = {
  scan_pending: k.quarantine.bodyScanPending,
  scanner_unavailable: k.quarantine.bodyScannerUnavailable,
  infected: k.quarantine.bodyInfected,
  unknown_sensitivity: k.quarantine.bodyUnknownSensitivity,
  encryption_unverified: k.quarantine.bodyEncryptionUnverified,
};

export interface QuarantineBannerProps {
  readonly reason: QuarantineReason;
  /** Only the document/version part is used; a quarantined file has no blocks. */
  readonly document?: Pick<Provenance, "document_id" | "version_id"> | undefined;
  readonly className?: string | undefined;
}

export function QuarantineBanner({ reason, document, className }: QuarantineBannerProps) {
  const { t } = useI18n();
  const titleId = useId();

  return (
    <aside
      className={`dga-quarantine${className ? ` ${className}` : ""}`}
      data-reason={reason}
      /* A standing condition, not a live interruption: `status`, not `alert`. */
      role="status"
      aria-labelledby={titleId}
    >
      <ShieldIcon className="dga-icon dga-quarantine__icon" />
      <div className="dga-quarantine__body">
        <p className="dga-quarantine__title" id={titleId}>{t(k.quarantine.title)}</p>
        <p className="dga-quarantine__text">{t(REASON_KEYS[reason])}</p>
        {document === undefined ? null : (
          <p className="dga-ref">
            <VisuallyHidden>{`${t(k.quarantine.documentRef)}: `}</VisuallyHidden>
            {formatDocumentRef(document)}
          </p>
        )}
      </div>
    </aside>
  );
}
