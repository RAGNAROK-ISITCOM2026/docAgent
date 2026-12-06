"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";

const INTERVAL_MS = 4_000;
/** A scan plus OCR that is still running after this long needs a person, not more polling. */
const GIVE_UP_MS = 10 * 60_000;

/**
 * Re-renders the server page while a document is being scanned or extracted, so the state and
 * the extracted text appear without a manual reload. It refreshes the RSC payload only (no new
 * request shape, no content in the URL), pauses while the tab is hidden, and stops after
 * `GIVE_UP_MS`. Renders nothing.
 */
export function RefreshWhilePending({ active }: { active: boolean }) {
  const router = useRouter();

  useEffect(() => {
    if (!active) return;
    const startedAt = Date.now();
    const timer = window.setInterval(() => {
      if (Date.now() - startedAt > GIVE_UP_MS) {
        window.clearInterval(timer);
        return;
      }
      if (document.visibilityState === "visible") router.refresh();
    }, INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [active, router]);

  return null;
}
