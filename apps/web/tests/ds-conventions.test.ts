import { describe, expect, it } from "bun:test";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

/** Static gates for the rules a reviewer cannot re-check by eye on every change:
 *  no physical CSS direction, no raw hex outside the token layer, no hardcoded
 *  French/Arabic/English label, and no secret-bearing prop name. */

const SRC = fileURLToPath(new URL("../ds/", import.meta.url));

function walk(dir: string, predicate: (f: string) => boolean): string[] {
  return readdirSync(dir).flatMap((entry) => {
    const full = join(dir, entry);
    if (statSync(full).isDirectory()) return walk(full, predicate);
    return predicate(entry) ? [full] : [];
  });
}

const cssFiles = walk(SRC, (f) => f.endsWith(".css"));
const sourceFiles = walk(SRC, (f) => f.endsWith(".tsx") || (f.endsWith(".ts") && !f.includes(".test.")));
const componentFiles = sourceFiles.filter((f) => f.includes("components"));
const rel = (f: string) => f.slice(SRC.length);

describe("RTL: logical properties only", () => {
  /** Physical offsets break Arabic. `left`/`right` are allowed only inside a
   *  `transform` or a gradient angle, which are not direction-dependent. */
  const FORBIDDEN =
    /\b(?:margin|padding|border|inset)-(?:left|right)\b|^\s*(?:left|right)\s*:|\btext-align:\s*(?:left|right)\b|\bfloat:\s*(?:left|right)\b/;

  it("declares no physical left/right property in any stylesheet", () => {
    const offenders: string[] = [];
    for (const file of cssFiles) {
      readFileSync(file, "utf8").split("\n").forEach((line, i) => {
        if (FORBIDDEN.test(line) && !line.includes("scaleX")) {
          offenders.push(`${rel(file)}:${i + 1} ${line.trim()}`);
        }
      });
    }
    expect(offenders).toEqual([]);
  });

  it("uses no physical direction in inline styles", () => {
    const offenders: string[] = [];
    for (const file of sourceFiles) {
      const text = readFileSync(file, "utf8");
      for (const bad of ["marginLeft", "marginRight", "paddingLeft", "paddingRight", "textAlign: \"left\""]) {
        if (text.includes(bad)) offenders.push(`${rel(file)}: ${bad}`);
      }
    }
    expect(offenders).toEqual([]);
  });
});

describe("tokens: no raw colour outside the token layer", () => {
  it("declares hex colours only in tokens.css", () => {
    const offenders = cssFiles
      .filter((f) => !f.endsWith("tokens.css"))
      .filter((f) => {
        // print.css legitimately forces pure black/white for paper.
        const text = readFileSync(f, "utf8");
        const hexes = text.match(/#[0-9A-Fa-f]{3,8}\b/g) ?? [];
        return hexes.some((h) => !["#fff", "#000", "#ffffff", "#000000"].includes(h.toLowerCase()));
      })
      .map(rel);
    expect(offenders).toEqual([]);
  });

  it("uses no hex or rgb() colour in a component", () => {
    const offenders = componentFiles
      .filter((f) => /#[0-9A-Fa-f]{6}\b|\brgba?\(/.test(readFileSync(f, "utf8")))
      .map(rel);
    expect(offenders).toEqual([]);
  });
});

describe("i18n: every string is a key", () => {
  /** A component may not contain a human-readable label. Latin letters with
   *  diacritics and any Arabic codepoint are the cheapest reliable tell. */
  const NON_ASCII_LABEL = /[À-ɏ؀-ۿݐ-ݿ]/;

  it("contains no French or Arabic literal in a component", () => {
    const offenders: string[] = [];
    for (const file of componentFiles) {
      readFileSync(file, "utf8").split("\n").forEach((line, i) => {
        if (NON_ASCII_LABEL.test(line)) offenders.push(`${rel(file)}:${i + 1}`);
      });
    }
    expect(offenders).toEqual([]);
  });

  it("routes every component label through t(...)", () => {
    const offenders: string[] = [];
    for (const file of componentFiles) {
      const text = readFileSync(file, "utf8");
      // A JSX text node that is a word rather than an expression is a label.
      for (const [, literal] of text.matchAll(/>\s*([A-Za-z][A-Za-z ']{3,})\s*</g)) {
        offenders.push(`${rel(file)}: >${literal}<`);
      }
    }
    expect(offenders).toEqual([]);
  });
});

describe("no secret and no network reaches this package", () => {
  it("declares no prop or identifier that would carry a credential", () => {
    const offenders: string[] = [];
    // `reason_key`/`labelKey`/`titleKey` are i18n keys, not credentials.
    const BAD = /\b(?:apiKey|api_key|accessToken|refreshToken|bearer|password|secret|credential|providerKey)\b/i;
    for (const file of sourceFiles) {
      if (file.includes("safety/redact")) continue; // the masker names them on purpose
      readFileSync(file, "utf8").split("\n").forEach((line, i) => {
        if (BAD.test(line)) offenders.push(`${rel(file)}:${i + 1} ${line.trim()}`);
      });
    }
    expect(offenders).toEqual([]);
  });

  it("performs no fetch, no logging and no storage access", () => {
    const offenders: string[] = [];
    const BAD = /\b(?:fetch\(|XMLHttpRequest|navigator\.sendBeacon|console\.\w+|localStorage|sessionStorage|document\.cookie)\b/;
    for (const file of sourceFiles) {
      readFileSync(file, "utf8").split("\n").forEach((line, i) => {
        if (BAD.test(line)) offenders.push(`${rel(file)}:${i + 1} ${line.trim()}`);
      });
    }
    expect(offenders).toEqual([]);
  });

  it("never injects markup, so document content cannot become HTML", () => {
    const offenders = sourceFiles
      .filter((f) => /dangerouslySetInnerHTML|innerHTML|new Function|eval\(/.test(readFileSync(f, "utf8")))
      .map(rel);
    expect(offenders).toEqual([]);
  });
});

describe("accessibility invariants", () => {
  it("keeps a focus style for every interactive element", () => {
    const base = readFileSync(join(SRC, "styles/base.css"), "utf8");
    expect(base).toMatch(/:focus-visible/);
    // Removing the outline without replacing it is the classic regression.
    expect(base).not.toMatch(/outline:\s*(?:none|0)\s*;/);
  });

  it("never hides focus in a component stylesheet", () => {
    const offenders = cssFiles
      .filter((f) => /outline:\s*(?:none|0)\s*;/.test(readFileSync(f, "utf8")))
      .map(rel);
    expect(offenders).toEqual([]);
  });

  it("gives the unsupported badge a non-colour carrier and the loudest border", () => {
    const css = readFileSync(
      join(SRC, "components/SectionStatusBadge/SectionStatusBadge.css"),
      "utf8",
    );
    expect(css).toMatch(/\.dga-badge--unsupported[\s\S]*--dga-border-width-finding/);
    const tsx = readFileSync(
      join(SRC, "components/SectionStatusBadge/SectionStatusBadge.tsx"),
      "utf8",
    );
    expect(tsx).toContain("findingQualifier");
    expect(tsx).toContain("AlertOctagonIcon");
  });

  it("respects prefers-reduced-motion at the token layer", () => {
    const tokens = readFileSync(join(SRC, "tokens/tokens.css"), "utf8");
    expect(tokens).toMatch(/@media \(prefers-reduced-motion: reduce\)/);
    expect(tokens).toMatch(/--dga-duration-base:\s*0ms/);
  });

  it("ships a print stylesheet that drops colour reliance", () => {
    const print = readFileSync(join(SRC, "styles/print.css"), "utf8");
    expect(print).toMatch(/@media print/);
    expect(print).toMatch(/dga-badge--unsupported/);
  });
});

describe("the app can reach every component the design system ships", () => {
  /** `components/ui.ts` is the single import point for `ds/`. When it listed only the
   *  components a surface happened to render, `EvidenceCard` was built, styled and covered by
   *  the contrast and redaction gates while being impossible to import — so nothing could
   *  exercise it and the gap read as "not built". A barrel that drops a component is the kind
   *  of omission no reviewer re-checks, so it is checked here instead. */
  const BARREL = fileURLToPath(new URL("../components/ui.ts", import.meta.url));

  it("re-exports every component ds/components declares", () => {
    const declared = [
      ...readFileSync(join(SRC, "components/index.ts"), "utf8").matchAll(
        /^export \{ (\w+)(?:, [\w, ]+)? \} from/gm,
      ),
    ].map((match) => match[1] as string);
    // Comments are stripped first: this file's own prose names the components, and matching
    // against it would pass for a component the export list had dropped.
    const barrel = readFileSync(BARREL, "utf8")
      .replace(/\/\*[\s\S]*?\*\//g, "")
      .replace(/\/\/.*$/gm, "");

    expect(declared.length).toBeGreaterThan(5);
    const missing = declared.filter(
      // `RunProgress` is re-exported under an alias to avoid a name collision.
      (name) => !new RegExp(`\\b${name}\\b`).test(barrel),
    );
    expect(missing).toEqual([]);
  });
});
