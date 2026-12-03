"use client";

// Consumes the I18nProvider context, which is client state: without this directive a
// server component rendering this crashes on useI18n().
import type { ReactElement } from "react";

import type { SectionStatus } from "../../contracts";
import { useI18n } from "../../i18n/index";
import { uiMessageKeys as k } from "../../i18n/keys";
import { VisuallyHidden } from "../../a11y/index";
import { AlertOctagonIcon, CheckIcon, HalfDiscIcon } from "../../icons/index";
import type { IconProps } from "../../icons/index";

/** An unsupported section is a finding, not an absence. It is therefore the only
 *  status drawn as a solid fill with a finding-weight border, it carries an
 *  alert glyph rather than a neutral one, and it states the qualifier in words
 *  so the emphasis survives greyscale, print and a screen reader.
 *
 *  Fail closed: a status this build does not know resolves to `unsupported`.
 *  Report data is untrusted at runtime even when the prop is contract-typed, and
 *  a claim whose support cannot be read must never be drawn as supported. */

const PRESENTATION: Record<
  SectionStatus,
  { readonly labelKey: string; readonly Icon: (p: IconProps) => ReactElement }
> = {
  supported: { labelKey: k.sectionStatus.supported, Icon: CheckIcon },
  partial: { labelKey: k.sectionStatus.partial, Icon: HalfDiscIcon },
  unsupported: { labelKey: k.sectionStatus.unsupported, Icon: AlertOctagonIcon },
};

const isKnown = (value: unknown): value is SectionStatus =>
  typeof value === "string" && Object.hasOwn(PRESENTATION, value);

export interface SectionStatusBadgeProps {
  readonly status: SectionStatus;
  /** Shown as a secondary count; omit rather than passing 0 for "unknown". */
  readonly citationCount?: number | undefined;
  readonly className?: string | undefined;
}

export function SectionStatusBadge({
  status,
  citationCount,
  className,
}: SectionStatusBadgeProps) {
  const { t } = useI18n();
  const resolved: SectionStatus = isKnown(status) ? status : "unsupported";
  const { labelKey, Icon } = PRESENTATION[resolved];
  const label = t(labelKey);

  return (
    <span
      className={`dga-chip dga-badge dga-badge--${resolved}${className ? ` ${className}` : ""}`}
      data-status={resolved}
      data-fallback={resolved === status ? undefined : "true"}
    >
      <Icon className="dga-icon" />
      <span>{label}</span>
      {resolved === "unsupported" ? (
        <VisuallyHidden>{` — ${t(k.sectionStatus.findingQualifier)}`}</VisuallyHidden>
      ) : null}
      {citationCount === undefined ? null : (
        <span className="dga-badge__count">
          <VisuallyHidden>{` — `}</VisuallyHidden>
          {t(k.sectionStatus.citationCount, { count: citationCount })}
        </span>
      )}
    </span>
  );
}
