"use client";

import { createContext, useContext, useMemo } from "react";
import type { ReactNode } from "react";
import type { Direction, I18nContextValue, MessageKey, MessageVars, Translate } from "./types.js";

const RTL_LANGUAGES = new Set(["ar", "he", "fa", "ur", "ckb", "ps", "dv", "yi"]);

export const directionForLocale = (locale: string): Direction =>
  RTL_LANGUAGES.has(locale.split("-")[0]?.toLowerCase() ?? "") ? "rtl" : "ltr";

/** `{name}` placeholders only. No HTML, no markup: an interpolated value may
 *  come from a document and is never allowed to become markup. */
const interpolate = (template: string, vars?: MessageVars): string =>
  vars === undefined
    ? template
    : template.replace(/\{(\w+)\}/g, (match, name: string) =>
        Object.hasOwn(vars, name) ? String(vars[name]) : match,
      );

export const createTranslate = (messages: Readonly<Record<MessageKey, string>>): Translate =>
  (key, vars) => interpolate(messages[key] ?? key, vars);

const identityTranslate: Translate = (key) => key;

const I18nContext = createContext<I18nContextValue>({
  t: identityTranslate,
  locale: "en",
  dir: "ltr",
});

export interface I18nProviderProps {
  readonly locale: string;
  readonly messages?: Readonly<Record<MessageKey, string>> | undefined;
  /** Override only when the surface already resolved direction server-side. */
  readonly dir?: Direction | undefined;
  readonly children: ReactNode;
}

export function I18nProvider({ locale, messages, dir, children }: I18nProviderProps) {
  const value = useMemo<I18nContextValue>(
    () => ({
      t: messages === undefined ? identityTranslate : createTranslate(messages),
      locale,
      dir: dir ?? directionForLocale(locale),
    }),
    [locale, messages, dir],
  );

  return (
    <I18nContext.Provider value={value}>
      <div className="dga-root" dir={value.dir} lang={value.locale}>
        {children}
      </div>
    </I18nContext.Provider>
  );
}

export const useI18n = (): I18nContextValue => useContext(I18nContext);
