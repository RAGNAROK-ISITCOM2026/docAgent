/** Self-hosted inline SVG set - no icon font, no CDN, no external request.
 *
 *  Every glyph is symmetric or direction-neutral: nothing here changes meaning
 *  when mirrored, so RTL needs no mirroring. Icons are decorative duplicates of
 *  a visible text label, so they are always `aria-hidden`. */

export interface IconProps {
  readonly className?: string | undefined;
}

const base = {
  viewBox: "0 0 16 16",
  fill: "none",
  stroke: "currentColor",
  strokeWidth: 1.6,
  strokeLinecap: "round",
  strokeLinejoin: "round",
  "aria-hidden": true,
  focusable: false,
} as const;

export function CheckIcon({ className = "dga-icon" }: IconProps) {
  return <svg {...base} className={className}><path d="M3 8.5 6.2 11.7 13 5" /></svg>;
}

/** Half-filled disc: "partial" reads as partial without colour. */
export function HalfDiscIcon({ className = "dga-icon" }: IconProps) {
  return (
    <svg {...base} className={className}>
      <circle cx="8" cy="8" r="5.5" />
      <path d="M8 2.5a5.5 5.5 0 0 1 0 11z" fill="currentColor" stroke="none" />
    </svg>
  );
}

/** Octagon + bang: the loudest shape in the set, reserved for a finding. */
export function AlertOctagonIcon({ className = "dga-icon" }: IconProps) {
  return (
    <svg {...base} className={className}>
      <path d="M5.6 1.8h4.8L14.2 5.6v4.8l-3.8 3.8H5.6L1.8 10.4V5.6z" />
      <path d="M8 5v3.6" />
      <path d="M8 11.2h.01" />
    </svg>
  );
}

export function ShieldIcon({ className = "dga-icon" }: IconProps) {
  return (
    <svg {...base} className={className}>
      <path d="M8 1.6 13.2 3.4v4.2c0 3.1-2.1 5.6-5.2 6.8-3.1-1.2-5.2-3.7-5.2-6.8V3.4z" />
      <path d="M8 5.4v3" />
      <path d="M8 10.6h.01" />
    </svg>
  );
}

export function LockIcon({ className = "dga-icon" }: IconProps) {
  return (
    <svg {...base} className={className}>
      <rect x="3.2" y="7" width="9.6" height="6.8" rx="1.4" />
      <path d="M5.6 7V5.2a2.4 2.4 0 0 1 4.8 0V7" />
    </svg>
  );
}

export function PlusIcon({ className = "dga-icon" }: IconProps) {
  return <svg {...base} className={className}><path d="M8 3.4v9.2" /><path d="M3.4 8h9.2" /></svg>;
}

export function MinusIcon({ className = "dga-icon" }: IconProps) {
  return <svg {...base} className={className}><path d="M3.4 8h9.2" /></svg>;
}

/** Two stacked bars: "modified", and symmetric so RTL is unaffected. */
export function ModifiedIcon({ className = "dga-icon" }: IconProps) {
  return <svg {...base} className={className}><path d="M3.4 6h9.2" /><path d="M3.4 10h9.2" /></svg>;
}

export function DotIcon({ className = "dga-icon" }: IconProps) {
  return (
    <svg {...base} className={className}>
      <circle cx="8" cy="8" r="3" fill="currentColor" stroke="none" />
    </svg>
  );
}

export function RingIcon({ className = "dga-icon" }: IconProps) {
  return <svg {...base} className={className}><circle cx="8" cy="8" r="4.4" /></svg>;
}

/** Bookmark-square: a citation anchor. Vertically symmetric, so no mirroring. */
export function CitationIcon({ className = "dga-icon" }: IconProps) {
  return (
    <svg {...base} className={className}>
      <rect x="2.6" y="2.2" width="10.8" height="11.6" rx="1.4" />
      <path d="M6.4 2.2v5.2L8 6.2l1.6 1.2V2.2" />
    </svg>
  );
}

export function CrossIcon({ className = "dga-icon" }: IconProps) {
  return (
    <svg {...base} className={className}><path d="M4 4l8 8" /><path d="M12 4l-8 8" /></svg>
  );
}
