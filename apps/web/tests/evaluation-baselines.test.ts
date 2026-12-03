import { describe, expect, test } from "bun:test";
import { readFileSync, readdirSync } from "node:fs";
import {
  FAMILIES,
  familyOf,
  findBaseline,
  readBaselines,
  tally,
  type Baseline,
} from "../lib/evaluation/baselines.ts";

/**
 * The Evaluation Dashboard is a parser with a page attached, so the parser is where it can lie.
 * Two failures matter more than any layout defect:
 *
 *  1. **Dropping the word `unmeasured`.** Fourteen files say it. A parser that returned an empty
 *     headline for them would render fourteen blank cells, and a blank cell reads as "fine" —
 *     exactly the fabrication this surface exists not to commit.
 *  2. **Losing the flagged figures.** The weak axes are marked by the *author's own bold*. If the
 *     emphasis scan breaks, the page silently becomes a scoreboard showing 93.33% and nothing
 *     else, which is the half-correct figure set `structure-selection.md` itself warns about.
 *
 * Expectations are read off the files rather than hardcoded, except the few figures quoted
 * verbatim from `structure-selection.md`. Those are quoted on purpose: the point is that the
 * page shows *those* numbers and not plausible ones.
 */

const DIR = new URL("../../../evaluation/baselines/", import.meta.url);

function sourceOf(id: string): string {
  return readFileSync(new URL(`${id}.md`, DIR), "utf8");
}

const registry = readBaselines();

describe("the baseline registry is read off disk", () => {
  test("the files were actually found", () => {
    // If this fails the rest is vacuous, so it is asserted first and on its own.
    expect(registry.kind).toBe("read");
  });

  test("every markdown file in the directory becomes a record, and none is invented", () => {
    if (registry.kind !== "read") throw new Error("registry unreadable");
    const onDisk = readdirSync(DIR)
      .filter((entry) => entry.endsWith(".md") && entry !== "README.md")
      .map((entry) => entry.replace(/\.md$/, ""))
      .sort();
    expect(registry.baselines.map((baseline) => baseline.id)).toEqual(onDisk);
  });

  test("README.md is not read as a metric", () => {
    if (registry.kind !== "read") throw new Error("registry unreadable");
    expect(registry.baselines.map((baseline) => baseline.id)).not.toContain("README");
  });
});

describe("`unmeasured` survives the parser", () => {
  test("every file whose source says `unmeasured` reports the state and the word", () => {
    if (registry.kind !== "read") throw new Error("registry unreadable");

    // Derived from the sources, not from a list: a gap closed tomorrow moves this assertion on
    // its own instead of leaving a stale expectation behind.
    const declared = registry.baselines.filter((baseline) =>
      /\|\s*\*\*current baseline\*\*\s*\|\s*\*\*`unmeasured`\*\*/.test(sourceOf(baseline.id)),
    );
    expect(declared.length).toBeGreaterThan(10);

    for (const baseline of declared) {
      expect(baseline.state, `${baseline.id} state`).toBe("unmeasured");
      // The literal word has to reach the screen. An empty string here is the defect.
      expect(baseline.headline, `${baseline.id} headline`).toBe("unmeasured");
    }
  });

  test("no record carries an empty headline while its file states one", () => {
    if (registry.kind !== "read") throw new Error("registry unreadable");
    for (const baseline of registry.baselines) {
      const stated = /\|\s*\*\*current (?:baseline|value)\*\*\s*\|(.+)\|/.exec(
        sourceOf(baseline.id),
      );
      if (stated === null) continue;
      expect(baseline.headline.length, `${baseline.id} lost its headline`).toBeGreaterThan(0);
    }
  });

  test("a headline the page shows is a substring of its own file", () => {
    // The anti-fabrication assertion: nothing rendered here was composed by this app.
    if (registry.kind !== "read") throw new Error("registry unreadable");
    for (const baseline of registry.baselines) {
      if (baseline.headline.length === 0) continue;
      const bare = sourceOf(baseline.id).replace(/[*`]/g, "");
      expect(bare, `${baseline.id}`).toContain(baseline.headline);
    }
  });

  test("the ledger counts add up to the number of files", () => {
    if (registry.kind !== "read") throw new Error("registry unreadable");
    const counts = tally(registry.baselines);
    const total = counts.measured + counts.unmeasured + counts.unverified + counts.unstated;
    expect(total).toBe(registry.baselines.length);
    // The proportion is the finding: far more gaps than figures.
    expect(counts.unmeasured).toBeGreaterThan(counts.measured);
  });
});

describe("a gate that did not run is not read as a pass", () => {
  test("`matcher verified; platform unverified by execution` lands on unverified", () => {
    // The ordering trap in `stateOf`: the word "verified" occurs in this headline, and a naive
    // check would classify an unrun gate as measured.
    const baseline = findBaseline(registry, "gate-log-leak");
    expect(baseline).not.toBeNull();
    expect(baseline?.state).toBe("unverified");
  });

  test("the two `unverified by execution` gates keep their counts in the headline", () => {
    for (const id of ["gate-erasure-e2e", "gate-inter-tenant"]) {
      const baseline = findBaseline(registry, id);
      expect(baseline?.state, id).toBe("unverified");
      // "0 of 15 stores proven" / "0 of 44 attacks attempted": the zero is the point.
      expect(baseline?.headline, id).toMatch(/0 of \d+/);
    }
  });
});

describe("structure-selection: the one pinnable baseline, and what it also says", () => {
  const baseline = findBaseline(registry, "structure-selection") as Baseline;

  test("it is the measured record, with its provenance intact", () => {
    expect(baseline).not.toBeNull();
    expect(baseline.state).toBe("measured");
    // Quoted verbatim: the dashboard is only worth anything if these are the figures on it.
    expect(baseline.headline).toBe("intent_accuracy = 0.9333 (n = 45)");
    expect(baseline.commit).toBe("e6a6203");
    expect(baseline.configHash).toBe("4cae6cc38f81f0fc");
    expect(baseline.datasetVersion).toContain("structure-selection-subjects-v1");
    expect(baseline.measurementDate).toBe("2026-12-03");
  });

  test("the no-threshold decision is carried as a statement, never as a blank", () => {
    // `null` here would render as an empty cell, and an empty threshold cell reads as "none
    // needed" rather than "argued against".
    expect(baseline.threshold).not.toBeNull();
    expect(baseline.threshold).toContain("not set");
  });

  test("the reason for having no threshold is readable, with both of its two grounds", () => {
    const note = baseline.notes.find((entry) => /why no threshold/i.test(entry.heading));
    expect(note).toBeDefined();
    const prose = (note?.paragraphs ?? []).join(" ");
    // One annotator on the weak axis, and n = 3 on some intents. Either alone blocks a gate.
    expect(prose).toContain("one annotator");
    expect(prose).toContain("n = 45");
    expect(prose).toMatch(/n = 3\b/);
  });

  test("the three weak spots are flagged, each beside the rest of its row", () => {
    const find = (rowLabel: string, column: string) =>
      baseline.flagged.find((figure) => figure.rowLabel === rowLabel && figure.column === column);

    // Modern Standard Arabic is the weakest language on domain, by over 25 points.
    expect(find("ar (MSA)", "domain")?.value).toBe("53.33%");
    // `extract` is the only intent that misses its own classification.
    expect(find("extract", "intent")?.value).toBe("60.00%");

    // `timeline` scores zero on domain — and its row carries `n = 3`, which is why the whole
    // row travels with the figure. 0/3 is a label question as much as a classifier one.
    const timeline = find("timeline", "domain");
    expect(timeline?.value).toBe("0.00%");
    expect(timeline?.row).toContain("3");
    expect(timeline?.columns).toContain("n");
  });

  test("the headline figure is flagged too, so the page cannot promote it alone", () => {
    const overall = baseline.flagged.find((figure) => /overall/i.test(figure.table));
    expect(overall?.value).toBe("93.33%");
    expect(overall?.column).toBe("intent");
  });

  test("every flagged figure's value appears in its own row", () => {
    for (const figure of baseline.flagged) {
      expect(figure.row, `${figure.table}/${figure.rowLabel}`).toContain(figure.value);
    }
  });

  test("the panel holds the four flagged figures and nothing else", () => {
    // Exact, not a lower bound: this file bolds exactly the headline and the three weak axes,
    // and a fifth entry appearing here would mean the emphasis scan started picking up prose.
    expect(baseline.flagged.length).toBe(4);
  });

  test("the caveat that stops the number being read as report quality is parsed", () => {
    const note = baseline.notes.find((entry) => /must not be read as/i.test(entry.heading));
    expect(note).toBeDefined();
    expect((note?.paragraphs ?? []).join(" ")).toContain("Report quality");
  });

  test("the breakdown tables are parsed with their headings and every row", () => {
    const headings = baseline.tables.map((table) => table.heading);
    expect(headings).toContain("Overall (n = 45)");
    expect(headings).toContain("Per language (n = 15 each)");
    expect(headings).toContain("Per expected intent");
    // Three languages, nine expected intents: the row counts of the source file.
    expect(
      baseline.tables.find((table) => table.heading.startsWith("Per language"))?.rows.length,
    ).toBe(3);
    expect(baseline.tables.find((table) => table.heading === "Per expected intent")?.rows.length).toBe(
      9,
    );
  });

  test("no markdown mark or link syntax survives into a rendered value", () => {
    const values = [
      baseline.headline,
      baseline.threshold ?? "",
      ...baseline.fields.map((field) => field.value),
      ...baseline.tables.flatMap((table) => table.rows.flat()),
      ...baseline.notes.flatMap((note) => note.paragraphs),
    ];
    for (const value of values) {
      expect(value, value.slice(0, 60)).not.toContain("**");
      expect(value, value.slice(0, 60)).not.toContain("`");
      expect(value, value.slice(0, 60)).not.toMatch(/\]\(/);
    }
  });
});

describe("a flagged figure is a figure, not a bolded sentence", () => {
  test("prose the file bolds stays out of the figures panel", () => {
    // `unit-coverage.md` bolds for emphasis throughout, including whole sentences. Eight real
    // figures plus eight bolded sentences made the panel unreadable, so the parser keeps only
    // what reads as a figure. The sentences are not lost: the record page renders every
    // breakdown table verbatim.
    const coverage = findBaseline(registry, "unit-coverage") as Baseline;
    expect(coverage).not.toBeNull();
    expect(coverage.flagged.length).toBeGreaterThan(0);
    for (const figure of coverage.flagged) {
      expect(figure.value.length, figure.value).toBeLessThanOrEqual(16);
      expect(figure.value, figure.value).toMatch(/\d/);
    }
    // The sentence that used to lead this panel.
    expect(coverage.flagged.map((figure) => figure.value).join(" ")).not.toContain("uncommitted");
  });

  test("every bolded prose cell is still reachable in a breakdown table", () => {
    const coverage = findBaseline(registry, "unit-coverage") as Baseline;
    const cells = coverage.tables.flatMap((table) => table.rows.flat());
    expect(cells.some((cell) => cell.includes("uncommitted"))).toBe(true);
  });

  test("a row label that is itself a figure is blanked, because it names nothing", () => {
    // The `Overall (n = 45)` table's first column is headed `language` and holds the
    // language-accuracy value, so taking it as a row name rendered "100.00% · intent".
    const baseline = findBaseline(registry, "structure-selection") as Baseline;
    const overall = baseline.flagged.find((figure) => /overall/i.test(figure.table));
    expect(overall?.rowLabel).toBe("");
    // The named rows keep their names.
    expect(baseline.flagged.filter((figure) => figure.rowLabel.length > 0).length).toBe(3);
  });
});

describe("families and lookup", () => {
  test("every record lands in a declared family", () => {
    if (registry.kind !== "read") throw new Error("registry unreadable");
    for (const baseline of registry.baselines) {
      expect(FAMILIES, baseline.id).toContain(familyOf(baseline));
    }
  });

  test("the families partition the registry with nothing left over", () => {
    if (registry.kind !== "read") throw new Error("registry unreadable");
    const counted = FAMILIES.map(
      (family) => registry.baselines.filter((baseline) => familyOf(baseline) === family).length,
    ).reduce((sum, n) => sum + n, 0);
    expect(counted).toBe(registry.baselines.length);
  });

  test("a crafted metric id selects nothing instead of naming a path", () => {
    for (const id of [
      "../README",
      "../../package",
      "structure-selection/../README",
      "STRUCTURE-SELECTION",
      "structure selection",
      "",
      "x".repeat(200),
    ]) {
      expect(findBaseline(registry, id), id).toBeNull();
    }
  });

  test("a well-formed id that names no file is null, not a guess", () => {
    expect(findBaseline(registry, "ocr-does-not-exist")).toBeNull();
  });

  /**
   * The assertion above passes even with the shape check removed — mutation-checked — because
   * the real guarantee is not the regex. `findBaseline` matches against records already read
   * from `readdirSync`, so a caller-supplied id is compared to a list and never interpolated
   * into a path at all. That is stronger than a pattern, and it is what this pins; the regex
   * stays as a cheap reject in front of it, not as the boundary.
   */
  test("a resolved id is always one the directory listing produced", () => {
    if (registry.kind !== "read") throw new Error("registry unreadable");
    const known = new Set(registry.baselines.map((baseline) => baseline.id));
    for (const id of [
      "structure-selection",
      "../README",
      "gate-log-leak",
      "structure-selection/../README",
      "ocr-does-not-exist",
    ]) {
      const found = findBaseline(registry, id);
      if (found === null) continue;
      expect(known.has(found.id), `${id} resolved to an unlisted record`).toBe(true);
      expect(found.id).toBe(id);
    }
  });

  test("no path is built from a caller-supplied id", () => {
    // Static check: the only place this module opens a file is inside `readBaselines`, over
    // entries from `readdirSync`. `findBaseline` must contain no path construction at all —
    // that is the property the test above relies on.
    const src = readFileSync(new URL("../lib/evaluation/baselines.ts", import.meta.url), "utf8");
    const start = src.indexOf("export function findBaseline");
    expect(start).toBeGreaterThan(0);
    const body = src.slice(start);
    expect(body).not.toContain("readFileSync");
    expect(body).not.toContain("path.join");
    expect(body).not.toContain("statSync");
  });
});
