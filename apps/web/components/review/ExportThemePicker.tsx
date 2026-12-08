"use client";

import { useId } from "react";
import { EXPORT_THEME_VALUES, type ExportTheme } from "@/lib/contracts";
import type { Translate } from "@/lib/i18n/client";

/**
 * The PDF look, as four cards a reader can compare at a glance.
 *
 * Native radios inside a fieldset, not buttons dressed as a radio group: arrow keys, the group
 * name and the checked state all come from the platform, in both directions. The preview is a
 * drawing of the page, built from tokens in `app/globals.css` § export themes — it is a
 * suggestion of the layout, never a rendering of the reader's document, so nothing here reads
 * document content.
 *
 * Shared by the review surface's export form and the floating assistant, so the two cannot
 * offer different themes or describe one differently.
 */
export function ExportThemePicker({
  value,
  onChange,
  t,
  compact = false,
}: {
  value: ExportTheme;
  onChange: (theme: ExportTheme) => void;
  t: Translate;
  /** The assistant panel is narrow: two columns, one description for the chosen theme. */
  compact?: boolean;
}) {
  // Two pickers can be on one page (the review rail and the assistant); a shared radio name
  // would make them one group and a click in one would clear the other.
  const name = useId();

  return (
    <fieldset className={compact ? "theme-picker theme-picker--compact" : "theme-picker"}>
      <legend className="dga-field-label">{t("review.export.theme")}</legend>
      <div className="theme-picker__grid">
        {EXPORT_THEME_VALUES.map((theme) => (
          <label key={theme} className="theme-card" data-checked={value === theme}>
            <input
              className="theme-card__input"
              type="radio"
              name={name}
              value={theme}
              checked={value === theme}
              onChange={() => onChange(theme)}
            />
            <span className={`theme-swatch theme-swatch--${theme}`} aria-hidden="true">
              <span className="theme-swatch__band" />
              <span className="theme-swatch__title" />
              <span className="theme-swatch__line" />
              <span className="theme-swatch__line" />
              <span className="theme-swatch__line theme-swatch__line--short" />
            </span>
            <span className="theme-card__name">{t(`review.export.theme.${theme}`)}</span>
            {compact ? null : (
              <span className="theme-card__description">
                {t(`review.export.theme.${theme}.description`)}
              </span>
            )}
          </label>
        ))}
      </div>
      {/* Compact cards drop their own line, so the chosen theme's description is said once
          beneath them: the reader never picks `original` without being told what it does. */}
      {compact ? (
        <p className="dga-help" aria-live="polite">
          {t(`review.export.theme.${value}.description`)}
        </p>
      ) : null}
    </fieldset>
  );
}
