import "../server-only";
import { readFileSync, readdirSync, statSync } from "node:fs";
import path from "node:path";

/**
 * Reads `evaluation/baselines/*.md` off disk.
 *
 * These are repository files, not an API resource: the baseline registry is the project's own
 * record of what has been measured, written by whoever ran the measurement, and `api-v1.yaml`
 * publishes no metric endpoint to read it from. So the Evaluation Dashboard is a renderer for
 * files in the tree, and that is deliberate — a dashboard reading a live metrics store would
 * show numbers nobody pinned to a commit.
 *
 * Nothing here computes, averages or defaults a figure. Every value that reaches the screen is
 * a string lifted out of a file, and a file that says `unmeasured` renders as `unmeasured`. A
 * fabricated metric is indistinguishable from a measured one once it is on a screen, which is
 * the whole reason this module parses instead of calculating.
 */

/** One row of a baseline file's leading `field | value` table. */
export type BaselineField = {
  readonly label: string;
  readonly value: string;
  /** The author's own emphasis. `**…**` in these files marks the figure that matters. */
  readonly emphasised: boolean;
};

export type BaselineTable = {
  readonly heading: string;
  readonly columns: readonly string[];
  readonly rows: readonly (readonly string[])[];
};

/**
 * A figure the baseline file itself puts in bold.
 *
 * The author of `structure-selection.md` bolded exactly the cells a reader must not miss — the
 * headline accuracy and the three weak spots — so the emphasis is the measurement's own
 * flagging. The dashboard surfaces that rather than applying its own idea of what counts as
 * bad, which would be a threshold by the back door.
 */
export type FlaggedFigure = {
  readonly table: string;
  readonly column: string;
  readonly rowLabel: string;
  readonly value: string;
  readonly columns: readonly string[];
  readonly row: readonly string[];
};

export type BaselineNote = {
  readonly heading: string;
  readonly paragraphs: readonly string[];
};

/**
 * Derived from the headline value's own words, never assigned. `measured` means the file states
 * a figure; the other three are the different ways these files say "no number here", and
 * collapsing them would hide that an unrun gate and an unbuildable metric are not the same
 * problem.
 */
export type BaselineState = "measured" | "unmeasured" | "unverified" | "unstated";

export type Baseline = {
  readonly id: string;
  readonly title: string;
  readonly state: BaselineState;
  /** `suite` for a measured metric, `gate` for a pass/fail control. From the file's own row. */
  readonly kind: "suite" | "gate" | "unknown";
  readonly suite: string | null;
  readonly metric: string | null;
  readonly headline: string;
  readonly threshold: string | null;
  readonly measurementDate: string | null;
  readonly datasetVersion: string | null;
  readonly commit: string | null;
  readonly configHash: string | null;
  readonly interpreter: string | null;
  readonly recordedBy: string | null;
  readonly direction: string | null;
  readonly unit: string | null;
  readonly fields: readonly BaselineField[];
  readonly tables: readonly BaselineTable[];
  readonly flagged: readonly FlaggedFigure[];
  readonly notes: readonly BaselineNote[];
};

export type BaselineRegistry =
  | { readonly kind: "read"; readonly baselines: readonly Baseline[] }
  /**
   * The files could not be read from this deployment. Stated, not papered over: an empty
   * dashboard that reads as "nothing is measured" would be a worse answer than an error.
   */
  | { readonly kind: "unreadable"; readonly reason: "not_found" | "not_readable" };

const FILE_NAME = /^[a-z0-9-]+\.md$/;
const H1 = /^#\s+(.+?)\s*$/;
const H2 = /^##\s+(.+?)\s*$/;
/** `###` subheads title the breakdown tables under a `##` section. */
const H3 = /^###\s+(.+?)\s*$/;

/** Markdown inline marks, removed for display: the text is the value, the marks are notation. */
function plain(cell: string): string {
  return cell
    .replace(/\*\*/g, "")
    .replace(/`/g, "")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .trim();
}

function isEmphasised(cell: string): boolean {
  return /\*\*[^*]+\*\*/.test(cell);
}

/**
 * Whether a cell reads as a figure rather than as prose.
 *
 * `unit-coverage.md` bolds for emphasis throughout, including whole sentences
 * ("dirty — wave 1 and wave 2 are uncommitted"). Those are real content and they stay in the
 * breakdown tables, which the record page renders verbatim — but they are not figures, and
 * putting them in the figures panel buried the three that matter under eight that did not.
 *
 * Deliberately a shape test and not a judgement about the number's size: a threshold applied
 * here would be a release gate invented by a renderer.
 */
function isFigure(value: string): boolean {
  return value.length > 0 && value.length <= 16 && /\d/.test(value);
}

function isSeparatorRow(cells: readonly string[]): boolean {
  return cells.length > 0 && cells.every((cell) => /^:?-{2,}:?$/.test(cell.trim()));
}

function splitRow(line: string): string[] {
  const trimmed = line.trim().replace(/^\|/, "").replace(/\|$/, "");
  return trimmed.split("|").map((cell) => cell.trim());
}

/**
 * Which of the four states the file is in, read off the headline value's own wording.
 *
 * Order matters. `gate-log-leak.md` says "matcher verified; platform unverified by execution",
 * which is neither measured nor nothing; it must land on `unverified` rather than be read as a
 * pass because the word "verified" occurs in it.
 */
function stateOf(headline: string): BaselineState {
  const value = headline.toLowerCase();
  if (value.length === 0 || value === "—" || value === "-") return "unstated";
  if (value.includes("unmeasured")) return "unmeasured";
  if (value.includes("unverified") || value.includes("not verified")) return "unverified";
  return "measured";
}

function fieldValue(fields: readonly BaselineField[], ...labels: readonly string[]): string | null {
  for (const label of labels) {
    const found = fields.find((field) => field.label.toLowerCase() === label);
    if (found && found.value.length > 0 && found.value !== "—" && found.value !== "-") {
      return found.value;
    }
  }
  return null;
}

/** `baseline — structure-selection` → `structure-selection`; the em dash is the file's own. */
function titleOf(raw: string | null, id: string): string {
  if (raw === null) return id;
  const parts = raw.split(/—|--/);
  return plain(parts.length > 1 ? (parts.at(-1) ?? raw) : raw);
}

function parse(id: string, source: string): Baseline {
  let heading: string | null = null;
  let section: string | null = null;
  let tableHeading: string | null = null;
  let inFence = false;

  const fields: BaselineField[] = [];
  const tables: BaselineTable[] = [];
  const flagged: FlaggedFigure[] = [];
  const notes: BaselineNote[] = [];

  let pendingColumns: string[] | null = null;
  let pendingRaw: string[][] = [];
  let pendingRows: string[][] = [];
  let paragraph: string[] = [];
  let noteParagraphs: string[] = [];

  const closeTable = () => {
    if (pendingColumns === null) return;
    const columns = pendingColumns;
    // The leading `field | value` table is the file's metadata, not a breakdown; it becomes
    // `fields`, so the provenance rows can be addressed by name.
    const isFieldTable =
      columns.length === 2 &&
      columns[0]?.toLowerCase() === "field" &&
      columns[1]?.toLowerCase() === "value";

    if (isFieldTable) {
      for (const row of pendingRaw) {
        const label = plain(row[0] ?? "");
        const raw = row[1] ?? "";
        if (label.length === 0) continue;
        fields.push({ label, value: plain(raw), emphasised: isEmphasised(raw) });
      }
    } else if (pendingRows.length > 0) {
      const name = tableHeading ?? section ?? id;
      tables.push({ heading: name, columns, rows: pendingRows });
      for (const [index, raw] of pendingRaw.entries()) {
        const row = pendingRows[index];
        if (row === undefined) continue;
        for (const [cellIndex, cell] of raw.entries()) {
          // The first cell names the row; bolding it marks the row, not a figure.
          if (cellIndex === 0 || !isEmphasised(cell)) continue;
          const value = plain(cell);
          if (!isFigure(value)) continue;
          // A row label that is itself a figure is not a label. The "Overall (n = 45)" table's
          // first column is headed `language` and holds the language-accuracy value, so taking
          // it as a name produced "100.00% · intent", which names nothing.
          const label = plain(raw[0] ?? "");
          flagged.push({
            table: name,
            column: plain(columns[cellIndex] ?? ""),
            rowLabel: isFigure(label) ? "" : label,
            value,
            columns,
            row,
          });
        }
      }
    }
    pendingColumns = null;
    pendingRaw = [];
    pendingRows = [];
  };

  const closeParagraph = () => {
    const text = paragraph.join(" ").trim();
    paragraph = [];
    if (text.length > 0) noteParagraphs.push(plain(text));
  };

  const closeSection = () => {
    closeParagraph();
    if (section !== null && noteParagraphs.length > 0) {
      notes.push({ heading: section, paragraphs: noteParagraphs });
    }
    noteParagraphs = [];
  };

  for (const line of source.split("\n")) {
    if (line.trimStart().startsWith("```")) {
      // A fenced block in these files is a reproduction command: provenance, not a figure.
      // Skipped rather than rendered as prose.
      closeTable();
      closeParagraph();
      inFence = !inFence;
      continue;
    }
    if (inFence) continue;

    const h3 = H3.exec(line);
    if (h3) {
      closeTable();
      closeParagraph();
      tableHeading = plain(h3[1] ?? "");
      continue;
    }

    const h2 = H2.exec(line);
    if (h2) {
      closeTable();
      closeSection();
      section = plain(h2[1] ?? "");
      tableHeading = null;
      continue;
    }

    const h1 = H1.exec(line);
    if (h1) {
      closeTable();
      heading = h1[1] ?? null;
      continue;
    }

    if (line.trimStart().startsWith("|")) {
      closeParagraph();
      const cells = splitRow(line);
      if (isSeparatorRow(cells)) continue;
      if (pendingColumns === null) {
        pendingColumns = cells.map(plain);
      } else {
        pendingRaw.push(cells);
        pendingRows.push(cells.map(plain));
      }
      continue;
    }

    closeTable();
    if (line.trim().length === 0) {
      closeParagraph();
      continue;
    }
    // A list item is its own line of prose, bulleted or numbered, so it is not glued onto the
    // previous sentence. `Why no threshold yet` is a two-item numbered list and it is the one
    // section a reader most needs to be able to read as two separate reasons.
    if (/^\s*(?:[-*]|\d+\.)\s/.test(line)) {
      closeParagraph();
      paragraph.push(line.replace(/^\s*(?:[-*]|\d+\.)\s/, ""));
      closeParagraph();
      continue;
    }
    paragraph.push(line.trim());
  }
  closeTable();
  closeSection();

  const headline =
    fields.find((field) => /current baseline|current value/i.test(field.label))?.value ?? "";

  const kind = fields.some((field) => field.label.toLowerCase() === "gate")
    ? "gate"
    : fields.some((field) => field.label.toLowerCase() === "suite")
      ? "suite"
      : "unknown";

  return {
    id,
    title: titleOf(heading, id),
    state: stateOf(headline),
    kind,
    suite: fieldValue(fields, "suite", "gate"),
    metric: fieldValue(fields, "metric"),
    headline,
    threshold: fieldValue(fields, "regression threshold", "declared floor"),
    measurementDate: fieldValue(fields, "measurement date"),
    datasetVersion: fieldValue(fields, "dataset id + version"),
    commit: fieldValue(fields, "commit"),
    configHash: fieldValue(fields, "config hash"),
    interpreter: fieldValue(fields, "interpreter"),
    recordedBy: fieldValue(fields, "recorded by"),
    direction: fieldValue(fields, "direction"),
    unit: fieldValue(fields, "unit"),
    fields,
    tables,
    flagged,
    notes,
  };
}

/**
 * Locates `evaluation/baselines/` by walking up from the working directory.
 *
 * A walk rather than one relative path, because the working directory differs between
 * `next dev` (apps/web) and the standalone server (`.next/standalone`), and a path that is
 * right in development and wrong in the image is the kind of difference nobody notices until
 * the dashboard is empty in production. `next.config.ts` adds the directory to the standalone
 * file trace so the files are there to find.
 */
function locate(): string | null {
  let dir = process.cwd();
  for (let depth = 0; depth < 8; depth += 1) {
    const candidate = path.join(dir, "evaluation", "baselines");
    try {
      if (statSync(candidate).isDirectory()) return candidate;
    } catch {
      // Not here; keep walking. A missing candidate is a wrong guess, not an error.
    }
    const parent = path.dirname(dir);
    if (parent === dir) break;
    dir = parent;
  }
  return null;
}

export function readBaselines(): BaselineRegistry {
  const directory = locate();
  if (directory === null) return { kind: "unreadable", reason: "not_found" };

  try {
    const baselines: Baseline[] = [];
    for (const entry of readdirSync(directory).sort()) {
      // README.md is the registry's own documentation, not a metric.
      if (!FILE_NAME.test(entry) || entry === "README.md") continue;
      const id = entry.replace(/\.md$/, "");
      baselines.push(parse(id, readFileSync(path.join(directory, entry), "utf8")));
    }
    return { kind: "read", baselines };
  } catch {
    return { kind: "unreadable", reason: "not_readable" };
  }
}

/** Counts per state, derived from the files. The dashboard never hardcodes "sixteen". */
export function tally(baselines: readonly Baseline[]): Record<BaselineState, number> {
  const counts: Record<BaselineState, number> = {
    measured: 0,
    unmeasured: 0,
    unverified: 0,
    unstated: 0,
  };
  for (const baseline of baselines) counts[baseline.state] += 1;
  return counts;
}

/** The four groups the registry already organises itself into, from the file-name prefix. */
export const FAMILIES = ["ocr", "rag", "agent", "platform", "gate"] as const;
export type Family = (typeof FAMILIES)[number];

export function familyOf(baseline: Baseline): Family {
  if (baseline.kind === "gate") return "gate";
  const prefix = baseline.id.split("-")[0] ?? "";
  return prefix === "ocr" || prefix === "rag" || prefix === "agent" ? prefix : "platform";
}

/** One baseline by id, with the id shape-checked so a path segment cannot name another file. */
export function findBaseline(
  registry: BaselineRegistry,
  id: string,
): Baseline | null {
  if (registry.kind !== "read") return null;
  if (!/^[a-z0-9-]{1,64}$/.test(id)) return null;
  return registry.baselines.find((baseline) => baseline.id === id) ?? null;
}
