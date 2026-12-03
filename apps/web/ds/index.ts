/** @docagent/ui - DocAgent's shared design system.
 *
 *  Consumers import `@docagent/ui/styles.css` once in the root layout and the
 *  components from here. Nothing in this package fetches, logs or persists. */

export * from "./components/index";
export * from "./tokens/index";
export * from "./i18n/index";
export * from "./icons/index";
export { VisuallyHidden, contrastRatio, relativeLuminance, CONTRAST_FLOOR } from "./a11y/index";
export {
  formatDocumentRef, formatLocator, formatFullRef, formatSourceHash, isCitable, shortId,
  redactSecrets, containsSecretShape, SECRET_MASK,
} from "./safety/index";
