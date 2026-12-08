import { translator } from "@/lib/i18n/client";
import { LOCALES, type Locale } from "@/lib/i18n/config";

/**
 * The floating assistant's help catalogue: platform questions answered instantly, on the
 * client, from the message catalogues — no model, no request, no log.
 *
 * Every topic is three catalogue entries per locale: `.title` (the chip), `.answer` (the reply)
 * and `.keywords` (comma-separated, matched against what the user typed). Keeping the keywords
 * in the catalogues means a translator who rewords an answer sees the words that lead to it, and
 * adding a topic is one id here plus three keys in each of fr/ar/en.
 *
 * The order is the chip order and breaks ties: the more specific topics come first.
 */
export const HELP_TOPICS = [
  "upload",
  "ask",
  "review",
  "editor",
  "export",
  "privacy",
  "admin",
] as const;

export type HelpTopic = (typeof HELP_TOPICS)[number];

export function isHelpTopic(value: unknown): value is HelpTopic {
  return typeof value === "string" && (HELP_TOPICS as readonly string[]).includes(value);
}

// Arabic letter variants a typist uses interchangeably. Escaped so this file carries no
// Arabic literal: the characters are data, and the catalogue is where Arabic text lives.
const ALEF_VARIANTS = /[آأإٱ]/g; // alef with madda / hamza / wasla
const ALEF = "ا";
const ALEF_MAKSURA = /ى/g;
const YEH = "ي";
const TEH_MARBUTA = /ة/g;
const HEH = "ه";
const TATWEEL = /ـ/g;
const ARABIC = /[؀-ۿ]/;

/**
 * Lower case, no diacritics (French accents and Arabic harakat alike), Arabic letter variants
 * folded, punctuation turned into spaces. Pure and total: any string in, a string out.
 */
export function normalizeForMatch(text: string): string {
  return text
    .normalize("NFD")
    .replace(/\p{M}/gu, "")
    .toLowerCase()
    .replace(ALEF_VARIANTS, ALEF)
    .replace(ALEF_MAKSURA, YEH)
    .replace(TEH_MARBUTA, HEH)
    .replace(TATWEEL, "")
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .trim();
}

function keywordsFor(locale: Locale, topic: HelpTopic): readonly string[] {
  const key = `agentDot.topic.${topic}.keywords`;
  const raw = translator(locale)(key);
  // A missing catalogue entry renders as the key itself; it must not become a keyword.
  if (raw === key) return [];
  return raw
    .split(",")
    .map(normalizeForMatch)
    .filter((keyword) => keyword.length > 0);
}

/**
 * Whether one normalised keyword occurs in the normalised text.
 *
 * Latin keywords match at the start of a word, so `export` finds "exporter" and "exports" but
 * `art` does not find "start". Arabic attaches its article and conjunctions to the front of the
 * word (`al-`, `wa-`, `bi-`), so an Arabic keyword matches anywhere inside a word instead. A
 * multi-word keyword matches as a phrase.
 */
function occurs(keyword: string, text: string, words: readonly string[]): boolean {
  if (keyword.includes(" ")) return ` ${text} `.includes(` ${keyword}`);
  if (ARABIC.test(keyword)) return words.some((word) => word.includes(keyword));
  return words.some((word) => word.startsWith(keyword));
}

function scoreIn(locale: Locale, text: string): HelpTopic | null {
  const words = text.split(" ");
  let best: HelpTopic | null = null;
  let bestScore = 0;
  for (const topic of HELP_TOPICS) {
    const score = keywordsFor(locale, topic).filter((keyword) => occurs(keyword, text, words))
      .length;
    // Strictly greater: on a tie the earlier, more specific topic keeps the answer.
    if (score > bestScore) {
      best = topic;
      bestScore = score;
    }
  }
  return best;
}

/**
 * The help topic a typed message is about, or `null`.
 *
 * The interface locale's keywords are tried first; only when none of them match are the other
 * locales tried, so a French reader who types in English still gets an answer, in French.
 */
export function matchHelpTopic(typed: string, locale: Locale): HelpTopic | null {
  const text = normalizeForMatch(typed);
  if (text.length === 0) return null;
  const own = scoreIn(locale, text);
  if (own !== null) return own;
  for (const other of LOCALES) {
    if (other === locale) continue;
    const found = scoreIn(other, text);
    if (found !== null) return found;
  }
  return null;
}
