"use client";

// Consumes the I18nProvider context, which is client state: without this directive a
// server component rendering this crashes on useI18n().
import type { Sensitivity } from "../../contracts";
import { useI18n } from "../../i18n/index";
import { uiMessageKeys as k } from "../../i18n/keys";
import { VisuallyHidden } from "../../a11y/index";
import { LockIcon } from "../../icons/index";

/** Fail closed: an unknown or missing level is displayed as `sensitive`, and the
 *  component says so, so a reviewer is never told a document is less protected
 *  than it is. */

const LABEL_KEYS: Record<Sensitivity, string> = {
  public: k.sensitivity.public,
  internal: k.sensitivity.internal,
  confidential: k.sensitivity.confidential,
  sensitive: k.sensitivity.sensitive,
};

const isKnown = (value: unknown): value is Sensitivity =>
  typeof value === "string" && Object.hasOwn(LABEL_KEYS, value);

export interface SensitivityTagProps {
  /** Accepts unknown input on purpose: the fallback is part of the contract. */
  readonly sensitivity: Sensitivity | string | null | undefined;
  readonly className?: string | undefined;
}

export function SensitivityTag({ sensitivity, className }: SensitivityTagProps) {
  const { t } = useI18n();
  const resolved: Sensitivity = isKnown(sensitivity) ? sensitivity : "sensitive";
  const fellBack = resolved !== sensitivity;

  return (
    <span
      className={`dga-chip dga-sensitivity dga-sensitivity--${resolved}${className ? ` ${className}` : ""}`}
      data-sensitivity={resolved}
      data-fallback={fellBack ? "true" : undefined}
    >
      <LockIcon className="dga-icon" />
      <VisuallyHidden>{`${t(k.sensitivity.legend)}: `}</VisuallyHidden>
      <span>{t(LABEL_KEYS[resolved])}</span>
      {fellBack ? (
        <span className="dga-sensitivity__fallback">{t(k.sensitivity.unknownFallback)}</span>
      ) : null}
    </span>
  );
}
