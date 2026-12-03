"use client";

import { useTransition } from "react";
import { useRouter } from "next/navigation";
import { THEMES, THEME_COOKIE, isTheme, type Theme } from "@/lib/theme";
import { translator } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";

/**
 * Switching theme rewrites the cookie and re-renders, exactly as `LocaleSwitch` does. The
 * attribute it ends up driving is `data-theme` on `<html>`, set by the root layout from the
 * same cookie, so the server renders the chosen theme on the first paint and there is no
 * flash of the wrong one.
 *
 * It does not touch the URL: a document's address must not depend on how it is lit.
 */
export function ThemeSwitch({ theme, locale }: { theme: Theme; locale: Locale }) {
  const router = useRouter();
  const [pending, startTransition] = useTransition();
  const t = translator(locale);

  const change = (next: string) => {
    if (!isTheme(next) || next === theme) return;
    // Not HttpOnly on purpose, same as the locale cookie: it is a UI preference, it carries no
    // identifier, and the switch has to work without a round trip. A year; `SameSite=Lax`.
    document.cookie = `${THEME_COOKIE}=${next}; path=/; max-age=31536000; samesite=lax`;
    startTransition(() => router.refresh());
  };

  return (
    <div className="theme-switch no-print">
      {/* Named for a screen reader; on a narrow header the control carries the label
          visually, so the text is not repeated beside it. */}
      <label className="dga-visually-hidden" htmlFor="theme-switch">
        {t("app.theme.label")}
      </label>
      {/* The glyph shows the theme in force; the select beside it stays the real control. */}
      <svg
        className="header-tool-icon"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinecap="round"
        strokeLinejoin="round"
        aria-hidden="true"
        focusable="false"
      >
        {theme === "dark" ? (
          <path d="M21 13A9 9 0 1 1 11 3a7 7 0 0 0 10 10z" />
        ) : (
          <>
            <circle cx="12" cy="12" r="4" />
            <path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
          </>
        )}
      </svg>
      <select
        id="theme-switch"
        className="dga-control"
        name="theme"
        defaultValue={theme}
        disabled={pending}
        onChange={(event) => change(event.currentTarget.value)}
      >
        {THEMES.map((value) => (
          <option key={value} value={value}>
            {t(`app.theme.${value}`)}
          </option>
        ))}
      </select>
    </div>
  );
}
