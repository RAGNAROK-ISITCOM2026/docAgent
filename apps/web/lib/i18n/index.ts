import { headers } from "next/headers";
import { translator, type Translate } from "./client";
import {
  DEFAULT_LOCALE,
  LOCALE_HEADER,
  directionOf,
  isLocale,
  type Direction,
  type Locale,
} from "./config";

export type { Translate } from "./client";
export { translator } from "./client";

/** Locale for the current request, as negotiated by middleware. */
export async function requestLocale(): Promise<Locale> {
  const value = (await headers()).get(LOCALE_HEADER);
  return isLocale(value) ? value : DEFAULT_LOCALE;
}

export async function i18n(): Promise<{ locale: Locale; dir: Direction; t: Translate }> {
  const locale = await requestLocale();
  return { locale, dir: directionOf(locale), t: translator(locale) };
}
