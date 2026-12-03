"use client";

import { useEffect, useState } from "react";
import { DEFAULT_LOCALE, isLocale, LOCALE_COOKIE } from "@/lib/i18n/config";
import { translator } from "@/lib/i18n/client";

/**
 * The typed error surface. It shows a catalogue message and the digest Next assigns, and never
 * the error's own message: an upstream payload, a filename or an excerpt could be in there.
 * Nothing is sent to a logger from here for the same reason.
 */
export default function Error({ reset, error }: { reset: () => void; error: Error & { digest?: string } }) {
  const [locale, setLocale] = useState(DEFAULT_LOCALE);

  useEffect(() => {
    const value = document.documentElement.lang;
    if (isLocale(value)) setLocale(value);
    else {
      const cookie = document.cookie
        .split(";")
        .map((part) => part.trim().split("="))
        .find(([name]) => name === LOCALE_COOKIE)?.[1];
      if (isLocale(cookie)) setLocale(cookie);
    }
  }, []);

  const t = translator(locale);

  return (
    <main id="main" className="app-main" role="alert">
      <div className="state-card state-card--error motion-rise">
        <p className="state-card__title">{t("app.error.title")}</p>
        <p className="muted">{t("app.error.body")}</p>
        {error.digest ? (
          <p className="subtle">
            {t("app.error.correlation")}: <code>{error.digest}</code>
          </p>
        ) : null}
        <button className="dga-button dga-button--primary" type="button" onClick={reset}>
          {t("app.error.retry")}
        </button>
      </div>
    </main>
  );
}
