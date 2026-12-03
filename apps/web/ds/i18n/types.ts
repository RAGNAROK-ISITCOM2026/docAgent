/** No component may contain a French, Arabic or English literal. Every string
 *  is a key resolved by the consumer's locale layer, which also owns number and
 *  date formatting. */

export type MessageKey = string;
export type MessageVars = Readonly<Record<string, string | number>>;

/** Returns the rendered string for a key. A missing key returns the key itself:
 *  never an invented English fallback, which would ship an untranslated label. */
export type Translate = (key: MessageKey, vars?: MessageVars) => string;

export type Direction = "ltr" | "rtl";

export interface I18nContextValue {
  readonly t: Translate;
  /** BCP 47 tag, e.g. `fr`, `ar`, `fr-TN`. */
  readonly locale: string;
  readonly dir: Direction;
}
