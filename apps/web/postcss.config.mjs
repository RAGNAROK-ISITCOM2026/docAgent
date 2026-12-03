/** Tailwind v4 is a PostCSS plugin. It layers ON TOP of the `ds/` token system, never in place
 *  of it: `app/globals.css` maps Tailwind's theme onto the `--dga-*` custom properties, so the
 *  83 contrast assertions in `tests/ds-contrast.test.ts` still govern every colour that reaches
 *  a screen. A utility that invented its own hex would escape that check. */
const config = {
  plugins: {
    "@tailwindcss/postcss": {},
  },
};

export default config;
