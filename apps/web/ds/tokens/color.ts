/** Semantic colour references. A component that needs a colour in an inline
 *  style uses these, never a hex. Names are semantic: there is no `blue-500`. */

import type { ColorTokenName } from "./palette";

export const cssVar = (token: ColorTokenName | string): string => `var(--dga-${token})`;

export const color = {
  bg: cssVar("color-bg"),
  surface: cssVar("color-surface"),
  surfaceSunken: cssVar("color-surface-sunken"),
  ink: cssVar("color-ink"),
  inkMuted: cssVar("color-ink-muted"),
  inkSubtle: cssVar("color-ink-subtle"),
  inkOnAccent: cssVar("color-ink-on-accent"),
  borderSubtle: cssVar("color-border-subtle"),
  border: cssVar("color-border"),
  borderStrong: cssVar("color-border-strong"),
  focus: cssVar("color-focus"),
} as const;

export const brand = {
  accent: cssVar("color-accent"),
  accentSoft: cssVar("color-accent-soft"),
  accentInkOnSoft: cssVar("color-accent-ink-on-soft"),
  brandAccent: cssVar("color-brand-accent"),
} as const;

/** The document as an object: the paper sheet, the highlighter, and a citation set on paper. */
export const documentColor = {
  paper: cssVar("color-paper"),
  paperInk: cssVar("color-paper-ink"),
  paperMuted: cssVar("color-paper-muted"),
  mark: cssVar("color-mark"),
  markInk: cssVar("color-mark-ink"),
  anchorOnPaper: cssVar("color-anchor-on-paper"),
} as const;

export const actionColor = {
  primary: cssVar("color-primary"),
  onPrimary: cssVar("color-on-primary"),
} as const;

export const severityColor = {
  info: cssVar("color-severity-info"),
  low: cssVar("color-severity-low"),
  medium: cssVar("color-severity-medium"),
  high: cssVar("color-severity-high"),
  critical: cssVar("color-severity-critical"),
} as const;

export const runStatusColor = {
  queued: cssVar("color-status-queued"),
  running: cssVar("color-status-running"),
  awaiting_review: cssVar("color-status-awaiting-review"),
  completed: cssVar("color-status-completed"),
  failed: cssVar("color-status-failed"),
  cancelled: cssVar("color-status-cancelled"),
} as const;

export const sensitivityColor = {
  public: cssVar("color-sensitivity-public"),
  internal: cssVar("color-sensitivity-internal"),
  confidential: cssVar("color-sensitivity-confidential"),
  sensitive: cssVar("color-sensitivity-sensitive"),
} as const;
