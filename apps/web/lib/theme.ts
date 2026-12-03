/** Theme is a presentation preference, like locale: it carries no identifier, so it is safe on
 *  the client and safe in a non-HttpOnly cookie.
 *
 *  `ds/tokens/tokens.css` has shipped a complete `[data-theme="dark"]` palette from the start -
 *  40 colour tokens, every one of them gated by the same contrast assertions as light - but
 *  nothing ever set the attribute, so none of it could reach a screen. This module is the
 *  switch that was missing, not a new palette.
 *
 *  Only `light` and `dark` are offered. A third "follow the system" value would need the dark
 *  values repeated inside a `prefers-color-scheme` block (custom properties cannot be aliased
 *  across a media query without restating them), and that copy would be drift no test watches -
 *  `ds-contrast.test.ts` reads exactly the two `[data-theme=...]` blocks. Resolving it on the
 *  client instead would need a render-blocking inline script, which the CSP in `middleware.ts`
 *  does not admit. So the preference stays explicit, and `light` stays the default the product
 *  is designed around.
 *
 *  No server import here on purpose: `ThemeSwitch` is a client component and imports this file.
 *  The cookie is read where it is needed, in the root layout.
 */
export const THEMES = ["light", "dark"] as const;
export type Theme = (typeof THEMES)[number];

/** Light is primary: the design is a document-first reading surface. */
export const DEFAULT_THEME: Theme = "light";

export const THEME_COOKIE = "docagent_theme";

export function isTheme(value: string | null | undefined): value is Theme {
  return typeof value === "string" && (THEMES as readonly string[]).includes(value);
}
