import type { Translate } from "@/lib/i18n/client";
import type { BaselineState } from "@/lib/evaluation/baselines";

/**
 * A baseline's state as a word with a shape beside it.
 *
 * Deliberately not a colour-only chip. `unmeasured` is the most important thing this surface
 * says, so it has to survive a greyscale print and a reader who cannot separate the hues: the
 * glyph is a second channel and the word is the carrier.
 *
 * `ds/` has no badge for this vocabulary — `SectionStatusBadge` is supported/partial/unsupported
 * and `SensitivityTag` is a data class — so this is a new word set, not a restyle of either.
 */
const GLYPH: Record<BaselineState, string> = {
  // A filled disc: a figure exists.
  measured: "M8 2.5a5.5 5.5 0 1 0 0 11 5.5 5.5 0 0 0 0-11z",
  // An empty ring: nothing was ever measured here.
  unmeasured: "M8 2.75a5.25 5.25 0 1 0 0 10.5 5.25 5.25 0 0 0 0-10.5z",
  // A ring struck through: the measurement was attempted and did not complete.
  unverified: "M8 2.75a5.25 5.25 0 1 0 0 10.5 5.25 5.25 0 0 0 0-10.5zM4.3 11.7 11.7 4.3",
  // A record-keeping gap rather than a measurement one.
  unstated: "M4 8h8",
};

export function StateBadge({ state, t }: { state: BaselineState; t: Translate }) {
  return (
    <span className="eval-state" data-state={state}>
      <svg
        className="eval-state__glyph"
        viewBox="0 0 16 16"
        fill={state === "measured" ? "currentColor" : "none"}
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinecap="round"
        aria-hidden="true"
        focusable="false"
      >
        <path d={GLYPH[state]} />
      </svg>
      {t(`evaluation.state.${state}`)}
    </span>
  );
}
