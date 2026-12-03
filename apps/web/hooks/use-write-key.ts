"use client";

import { useCallback, useRef } from "react";

/**
 * One idempotency key per *logical* write, not per click.
 *
 * `crypto.randomUUID()` called inside a submit handler mints a new key on every attempt, so a
 * double-click, an impatient second submit, or a client-side retry each arrive upstream under a
 * different key and are each applied — the exact failure the key exists to prevent. The key is
 * minted once, held across every attempt at the same submission, and rotated only once a write
 * has actually succeeded. Rotating on success is what keeps a deliberate later write (a genuine
 * re-run of the same job) a *different* write rather than a replay of the first.
 *
 * The BFF never forwards this value as given: it is one input to the `Idempotency-Key` header
 * derived in `lib/bff/headers.ts`, which also scopes it to the caller.
 */
export function useWriteKey(): readonly [() => string, () => void] {
  const key = useRef<string | null>(null);

  const current = useCallback(() => (key.current ??= crypto.randomUUID()), []);
  const rotate = useCallback(() => {
    key.current = null;
  }, []);

  return [current, rotate];
}
