import type { CSSProperties } from "react";
import { formatInteger } from "@/lib/format";
import type { Document } from "@/lib/contracts";
import type { Locale } from "@/lib/i18n/config";
import type { Translate } from "@/lib/i18n/client";

/**
 * Where the library stands, counted across the pipeline it moves through.
 *
 * Deliberately not a row of KPI tiles: these seven numbers are one distribution, and the bar
 * under each is the share of the library sitting at that step. The count is a label on the
 * measure, not the measure itself.
 *
 * It holds no rule about what a state means — the states are the contract's own enum, and the
 * labels come from the catalogue.
 */
const STEPS = [
  "quarantined",
  "scanning",
  "accepted",
  "extracting",
  "ready",
  "needs_review",
  "rejected",
] as const;

/** The step that is a call on a human, so it is the one allowed to be loud. */
const ATTENTION = "needs_review";

export function Pipeline({
  items,
  locale,
  t,
}: {
  items: readonly Document[];
  locale: Locale;
  t: Translate;
}) {
  if (items.length === 0) return null;

  const counts = new Map<string, number>();
  for (const document of items) {
    counts.set(document.state, (counts.get(document.state) ?? 0) + 1);
  }
  const total = items.length;

  return (
    <section
      className="motion-rise"
      style={{ "--i": 1 } as CSSProperties}
      aria-labelledby="pipeline-title"
    >
      <h2 id="pipeline-title" className="dga-visually-hidden">
        {t("workspace.list.column.state")}
      </h2>
      <ol className="pipeline">
        {STEPS.map((state) => {
          const count = counts.get(state) ?? 0;
          const share = total === 0 ? 0 : Math.round((count / total) * 100);
          return (
            <li
              className="pipeline-step"
              key={state}
              data-empty={count === 0 ? "true" : "false"}
              data-attention={state === ATTENTION && count > 0 ? "true" : "false"}
            >
              <span className="pipeline-count">{formatInteger(locale, count)}</span>
              <span className="pipeline-name">{t(`document.state.${state}`)}</span>
              {/* The share is stated in the bar's label, so the bar is never the
                  only carrier. */}
              <span className="pipeline-bar">
                {/* Grows from the reading edge once the row has arrived. */}
                <span
                  className="motion-grow-x"
                  style={{ inlineSize: `${share}%`, "--d": "320ms" } as CSSProperties}
                />
              </span>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
