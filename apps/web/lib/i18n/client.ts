import ar from "../../messages/ar.json";
import en from "../../messages/en.json";
import fr from "../../messages/fr.json";
import { DEFAULT_LOCALE, type Locale } from "./config";

// A flat key space (`workspace.upload.title`) keeps lookup a single map read and makes a
// missing key visible in a diff of the two catalogs. Both ship to the browser: they are UI
// copy, they carry no identifier, and a locale switch must not need a round trip.
type Catalog = Record<string, string>;

const CATALOGS: Record<Locale, Catalog> = { fr, ar, en };

export type Translate = (key: string, values?: Record<string, string | number>) => string;

function interpolate(template: string, values?: Record<string, string | number>): string {
  if (!values) return template;
  return template.replace(/\{(\w+)\}/g, (match, name: string) =>
    name in values ? String(values[name]) : match,
  );
}

export function translator(locale: Locale): Translate {
  const catalog = CATALOGS[locale];
  const fallback = CATALOGS[DEFAULT_LOCALE];
  return (key, values) => {
    const template = catalog[key] ?? fallback[key];
    // A missing key renders as the key: visible in review, never a half-translated sentence.
    return template === undefined ? key : interpolate(template, values);
  };
}
