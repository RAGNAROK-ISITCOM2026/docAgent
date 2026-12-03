"use client";

import { useCallback, useState } from "react";
import type { CitationTarget } from "@/components/ui";
import { useReducedMotion } from "./use-reduced-motion";

/**
 * Holds the citation a reader selected and scrolls to the matching block. A citation is a
 * target, never an action: selecting one moves the view and does nothing else.
 *
 * The target is `CitationTarget` — what `CitationLink` emits once it has verified the
 * provenance is citable — not a raw `Provenance`, so an unverifiable reference can never
 * become a navigation.
 */
export function useCitationTarget(): {
  target: CitationTarget | null;
  select: (target: CitationTarget) => void;
  clear: () => void;
} {
  const [target, setTarget] = useState<CitationTarget | null>(null);
  const reducedMotion = useReducedMotion();

  const select = useCallback(
    (next: CitationTarget) => {
      setTarget(next);
      // Both parts are contract-constrained upstream, so the id cannot be shaped by content.
      const element = document.getElementById(`block-${next.page_number}-${next.block_id}`);
      element?.scrollIntoView({
        behavior: reducedMotion ? "auto" : "smooth",
        block: "center",
      });
      // Moving focus is what makes the jump work with a keyboard and a screen reader.
      if (element instanceof HTMLElement) element.focus({ preventScroll: true });
    },
    [reducedMotion],
  );

  const clear = useCallback(() => setTarget(null), []);

  return { target, select, clear };
}
