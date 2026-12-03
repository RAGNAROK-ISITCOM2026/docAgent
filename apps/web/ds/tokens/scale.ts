/** Non-colour token references: type, space, radius, elevation, motion, layers. */

const v = (name: string): string => `var(--dga-${name})`;

/** `serif` is the document's voice, `sans` the system's, `mono` machine references. */
export const fontFamily = {
  sans: v("font-sans"),
  serif: v("font-serif"),
  mono: v("font-mono"),
} as const;

export const fontSize = {
  "2xs": v("font-size-2xs"),
  xs: v("font-size-xs"),
  sm: v("font-size-sm"),
  md: v("font-size-md"),
  lg: v("font-size-lg"),
  xl: v("font-size-xl"),
  "2xl": v("font-size-2xl"),
  "3xl": v("font-size-3xl"),
  "4xl": v("font-size-4xl"),
  "5xl": v("font-size-5xl"),
} as const;

export const fontWeight = {
  regular: v("font-weight-regular"),
  medium: v("font-weight-medium"),
  semibold: v("font-weight-semibold"),
  bold: v("font-weight-bold"),
} as const;

export const lineHeight = {
  tight: v("line-height-tight"),
  normal: v("line-height-normal"),
  relaxed: v("line-height-relaxed"),
} as const;

export const space = {
  0: v("space-0"), 1: v("space-1"), 2: v("space-2"), 3: v("space-3"),
  4: v("space-4"), 5: v("space-5"), 6: v("space-6"), 8: v("space-8"),
  10: v("space-10"), 12: v("space-12"), 14: v("space-14"), 16: v("space-16"),
  20: v("space-20"),
} as const;

export const radius = {
  none: v("radius-none"), sm: v("radius-sm"), md: v("radius-md"),
  lg: v("radius-lg"), xl: v("radius-xl"), "2xl": v("radius-2xl"),
  pill: v("radius-pill"),
} as const;

export const elevation = {
  0: v("elevation-0"), 1: v("elevation-1"), 2: v("elevation-2"), 3: v("elevation-3"),
  paper: v("elevation-paper"),
} as const;

/** The logo's violet-to-blue accent. Decorative only: never behind body text. */
export const gradient = { brand: v("gradient-brand") } as const;

export const motion = {
  durationInstant: v("duration-instant"),
  durationFast: v("duration-fast"),
  durationBase: v("duration-base"),
  durationSlow: v("duration-slow"),
  easingStandard: v("easing-standard"),
  easingEmphasized: v("easing-emphasized"),
} as const;

export const layer = {
  base: v("layer-base"), sticky: v("layer-sticky"), overlay: v("layer-overlay"),
  dialog: v("layer-dialog"), toast: v("layer-toast"),
} as const;
