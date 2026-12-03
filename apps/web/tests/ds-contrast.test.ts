import { describe, expect, it } from "bun:test";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { contrastRatio, CONTRAST_FLOOR } from "../ds/a11y/contrast.ts";
import { palettes, lightPalette, darkPalette } from "../ds/tokens/palette.ts";
import type { ColorTokenName, ThemeName } from "../ds/tokens/palette.ts";

/** Every token pair a component actually ships, with the WCAG 2.2 floor that
 *  applies to it. A pair below its floor fails the build - this is the gate, not
 *  a report. `border-subtle` is absent on purpose: it is a decorative divider
 *  and never the sole boundary of a control (1.4.11 does not apply). */
const PAIRS: readonly {
  readonly fg: ColorTokenName;
  readonly bg: ColorTokenName;
  readonly floor: number;
}[] = [
  { fg: "color-ink", bg: "color-bg", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-ink", bg: "color-surface", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-ink", bg: "color-surface-sunken", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-ink-muted", bg: "color-surface", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-ink-muted", bg: "color-bg", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-ink-subtle", bg: "color-surface", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-accent", bg: "color-surface", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-accent", bg: "color-bg", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-ink-on-accent", bg: "color-accent", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-accent-ink-on-soft", bg: "color-accent-soft", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-brand-accent", bg: "color-surface", floor: CONTRAST_FLOOR.bodyText },

  // 1.4.11: meaningful boundaries and the focus indicator.
  { fg: "color-border", bg: "color-surface", floor: CONTRAST_FLOOR.uiComponent },
  { fg: "color-border", bg: "color-bg", floor: CONTRAST_FLOOR.uiComponent },
  { fg: "color-border-strong", bg: "color-surface", floor: CONTRAST_FLOOR.uiComponent },
  { fg: "color-focus", bg: "color-surface", floor: CONTRAST_FLOOR.uiComponent },
  { fg: "color-focus", bg: "color-bg", floor: CONTRAST_FLOOR.uiComponent },

  { fg: "color-severity-info", bg: "color-surface", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-severity-low", bg: "color-surface", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-severity-medium", bg: "color-surface", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-severity-high", bg: "color-surface", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-severity-critical", bg: "color-surface", floor: CONTRAST_FLOOR.bodyText },

  { fg: "color-status-queued", bg: "color-surface", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-status-running", bg: "color-surface", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-status-awaiting-review", bg: "color-surface", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-status-completed", bg: "color-surface", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-status-failed", bg: "color-surface", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-status-cancelled", bg: "color-surface", floor: CONTRAST_FLOOR.bodyText },

  { fg: "color-support-supported-ink", bg: "color-support-supported-bg", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-support-partial-ink", bg: "color-support-partial-bg", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-support-unsupported-ink", bg: "color-support-unsupported-bg", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-support-unsupported-on-fill", bg: "color-support-unsupported-fill", floor: CONTRAST_FLOOR.bodyText },

  { fg: "color-sensitivity-public", bg: "color-surface", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-sensitivity-internal", bg: "color-surface", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-sensitivity-confidential", bg: "color-surface", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-sensitivity-sensitive", bg: "color-surface", floor: CONTRAST_FLOOR.bodyText },

  { fg: "color-diff-added-ink", bg: "color-diff-added-bg", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-diff-removed-ink", bg: "color-diff-removed-bg", floor: CONTRAST_FLOOR.bodyText },
  // The passage itself stays ink on the tinted diff background.
  { fg: "color-ink", bg: "color-diff-added-bg", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-ink", bg: "color-diff-removed-bg", floor: CONTRAST_FLOOR.bodyText },

  // The document as an object: text on the paper sheet, a highlighted passage, and a citation
  // set on paper (the dark-theme accent is too light for a light sheet, hence anchor-on-paper).
  { fg: "color-paper-ink", bg: "color-paper", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-paper-muted", bg: "color-paper", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-mark-ink", bg: "color-mark", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-anchor-on-paper", bg: "color-paper", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-anchor-on-paper", bg: "color-mark", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-on-primary", bg: "color-primary", floor: CONTRAST_FLOOR.bodyText },
  { fg: "color-primary", bg: "color-bg", floor: CONTRAST_FLOOR.uiComponent },
];

const THEMES: readonly ThemeName[] = ["light", "dark"];

describe("token contrast (WCAG 2.2 AA)", () => {
  for (const theme of THEMES) {
    describe(theme, () => {
      for (const { fg, bg, floor } of PAIRS) {
        it(`${fg} on ${bg} >= ${floor}:1`, () => {
          const palette = palettes[theme];
          const ratio = contrastRatio(palette[fg], palette[bg]);
          expect(
            ratio,
            `${theme}: ${fg} on ${bg} is ${ratio.toFixed(2)}:1, floor ${floor}:1`,
          ).toBeGreaterThanOrEqual(floor);
        });
      }
    });
  }

  it("defines every colour token in both themes", () => {
    expect(Object.keys(darkPalette).sort()).toEqual(Object.keys(lightPalette).sort());
  });
});

/** palette.ts exists only so the test above can do arithmetic. If it drifts from
 *  tokens.css, the gate is measuring colours the browser never renders. */
describe("palette.ts matches tokens.css", () => {
  const css = readFileSync(
    fileURLToPath(new URL("../ds/tokens/tokens.css", import.meta.url)),
    "utf8",
  );

  const blockFor = (selector: string): string => {
    const start = css.indexOf(selector);
    expect(start, `missing selector ${selector}`).toBeGreaterThanOrEqual(0);
    const open = css.indexOf("{", start);
    const close = css.indexOf("\n}", open);
    return css.slice(open, close);
  };

  const parse = (block: string): Map<string, string> => {
    const out = new Map<string, string>();
    for (const [, name, value] of block.matchAll(/--dga-([a-z0-9-]+):\s*(#[0-9A-Fa-f]{3,8})\s*;/g)) {
      if (name !== undefined && value !== undefined) out.set(name, value.toUpperCase());
    }
    return out;
  };

  const blocks: Record<ThemeName, Map<string, string>> = {
    light: parse(blockFor('[data-theme="light"]')),
    dark: parse(blockFor('[data-theme="dark"]')),
  };

  for (const theme of THEMES) {
    it(`${theme}: every token has the same value in CSS and TS`, () => {
      const fromCss = blocks[theme];
      for (const [name, value] of Object.entries(palettes[theme])) {
        expect(fromCss.get(name), `--dga-${name} missing from tokens.css`).toBe(value.toUpperCase());
      }
    });

    it(`${theme}: tokens.css declares no colour absent from palette.ts`, () => {
      for (const name of blocks[theme].keys()) {
        expect(Object.hasOwn(palettes[theme], name), `--dga-${name} is not in palette.ts`).toBe(true);
      }
    });
  }
});
