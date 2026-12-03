/** DocAgent's design system.
 *
 *  This was the `packages/ui` workspace package, which no longer exists: the source moved here,
 *  into the only app that consumed it. `app/layout.tsx` imports `@/ds/styles/index.css` once and
 *  surfaces import the components through `components/ui.ts`, never from here directly.
 *  Nothing in this directory fetches, logs or persists. */

export * from "./components/index";
export * from "./tokens/index";
export * from "./i18n/index";
export * from "./icons/index";
export { VisuallyHidden, contrastRatio, relativeLuminance, CONTRAST_FLOOR } from "./a11y/index";
export {
  formatDocumentRef, formatLocator, formatFullRef, formatSourceHash, isCitable, shortId,
  redactSecrets, containsSecretShape, SECRET_MASK,
} from "./safety/index";
