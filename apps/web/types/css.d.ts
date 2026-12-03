/** Side-effect stylesheet imports (`app/layout.tsx`).
 *
 *  The bundler turns these into a stylesheet; there is no module value to bind. The body is
 *  deliberately empty rather than shorthand (`declare module "*.css";`), because shorthand
 *  types the module as `any` and would silently accept `import styles from "./x.css"` —
 *  which is not how this app loads CSS. An empty body keeps a value import an error.
 *
 *  Not covered by `next-env.d.ts`: it only references `next` and `next/image-types/global`,
 *  neither of which declares a stylesheet module.
 */
declare module "*.css" {}
