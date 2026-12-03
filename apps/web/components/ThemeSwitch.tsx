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
