"use client";

import { useSyncExternalStore } from "react";
import type { Provenance } from "@/lib/contracts";

/**
 * The scope a reader attaches to the next agent run: **one block, by reference only.**
 *
 * This module exists to make one rule structural rather than remembered. `JobRequest.subject`
 * is the reader's own question — personal data, forwarded and never logged — and
 * `app/api/jobs/route.ts` says why it may come from nowhere else: "a subject composed from
 * retrieved document text would let a document write its own instruction." A scope is therefore
 * a *locator*, not a passage. `BlockScope` has no field that could hold prose, `composeSubject`
 * takes no document text, and neither can be made to carry one without changing the type.
 *
 * The agent resolves the block from the Document IR server-side, where the ACL and the tenant
 * filter already apply. The browser sends a page number and a block id, and nothing else.
 *
 * ## Why a module-scoped store
 *
 * The block lives in the document column and the composer lives in the aside; the reader page
 * is a server component, so the two are siblings with no client parent that could hold state
 * and no provider that could be mounted above both. A module store is the one mechanism that
 * reaches both without turning that server component into a client component — which would
 * ship the whole document body into the client bundle to pass one page number.
 *
 * The store is keyed by `document_id`: client-side navigation keeps this module alive, and a
 * scope left over from the previous document would send a locator belonging to another
 * document. `useBlockScope(documentId)` returns `null` rather than that.
 */

/** api-v1.yaml: `JobRequest.subject` is `maxLength: 2000`, and the BFF re-checks it. */
export const MAX_SUBJECT = 2000;

/**
 * `block_id` is document-derived: `schemas/common/provenance.json` constrains it to 1..64
 * characters and **no pattern at all**, so the OCR pipeline could hand us an id containing a
 * newline, a bracket, or a bidi override. Such an id in the subject would let a document shape
 * the text around the marker — the injection this module is arranged to prevent.
 *
 * So the id is admitted only in the alphabet ADR 0019 already uses for opaque identifiers.
 * Anything else is not a scope: the block simply offers no selection.
 */
const BLOCK_ID = /^[A-Za-z0-9_.:-]{1,64}$/;

/** No text field, by construction. See the module comment. */
export interface BlockScope {
  readonly page_number: number;
  readonly block_id: string;
}

/**
 * The only way a `Provenance` becomes a scope. It re-validates rather than trusting
 * `isCitable`, because citability is about whether a reference can be *shown* and this is about
 * whether it can be *sent*.
 */
export function asBlockScope(provenance: unknown): BlockScope | null {
  if (typeof provenance !== "object" || provenance === null) return null;
  const candidate = provenance as Partial<Provenance>;
  const page = candidate.page_number;
  const block = candidate.block_id;
  if (typeof page !== "number" || !Number.isInteger(page) || page < 1 || page > 100_000) {
    return null;
  }
  if (typeof block !== "string" || !BLOCK_ID.test(block)) return null;
  return { page_number: page, block_id: block };
}

export function isSameScope(a: BlockScope | null, b: BlockScope | null): boolean {
  if (a === null || b === null) return a === b;
  return a.page_number === b.page_number && a.block_id === b.block_id;
}

/** The locator, for the catalogue's `reader.scope.ref` and for the marker below. */
export function formatScopeRef(scope: BlockScope): string {
  return `p.${scope.page_number} / ${scope.block_id}`;
}

/**
 * The scope marker appended to the subject. Deliberately **not** localised and deliberately
 * ASCII: it is a machine marker the worker parses, not a sentence a reader reads, and a
 * translated or bidi-bearing marker would be a different string in every locale.
 */
export function scopeMarker(scope: BlockScope): string {
  return `[scope: ${formatScopeRef(scope)}]`;
}

/** What the reader may type, so the composed subject always fits the contract. */
export function instructionLimit(scope: BlockScope | null): number {
  return scope === null ? MAX_SUBJECT : MAX_SUBJECT - scopeMarker(scope).length - 2;
}

/**
 * The subject actually sent: the reader's words, then the marker, separated by a blank line.
 *
 * `instruction` is the only free text, and it comes from the textarea. The scope contributes a
 * locator. There is no third argument and no place to put one.
 */
export function composeSubject(instruction: string, scope: BlockScope | null): string {
  const words = instruction.trim();
  if (scope === null || words.length === 0) return words;
  return `${words}\n\n${scopeMarker(scope)}`;
}

// ------------------------------------------------------------------ the store

interface ScopeState {
  readonly documentId: string;
  readonly scope: BlockScope;
}

let current: ScopeState | null = null;
const listeners = new Set<() => void>();

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

// Returns the same reference until a selection changes, which is what useSyncExternalStore needs.
const snapshot = (): ScopeState | null => current;
// The server renders no selection: a scope is something the reader just did.
const serverSnapshot = (): ScopeState | null => null;

export function selectBlockScope(documentId: string, scope: BlockScope | null): void {
  current = scope === null ? null : { documentId, scope };
  for (const listener of listeners) listener();
}

export function useBlockScope(documentId: string): BlockScope | null {
  const state = useSyncExternalStore(subscribe, snapshot, serverSnapshot);
  return state !== null && state.documentId === documentId ? state.scope : null;
}

/**
 * Brings the scoped block into view when the document column renders it. Silent when it does
 * not: the selection itself is the control's effect and is always visible in the composer, so
 * an absent block makes the jump a no-op rather than a control that did nothing.
 *
 * Both halves of the id are validated above, so a block id cannot be shaped into a selector.
 */
export function revealBlock(scope: BlockScope, reducedMotion: boolean): void {
  const element = document.getElementById(`block-${scope.page_number}-${scope.block_id}`);
  if (!(element instanceof HTMLElement)) return;
  element.scrollIntoView({ behavior: reducedMotion ? "auto" : "smooth", block: "center" });
  element.focus({ preventScroll: true });
}

/**
 * The addressable blocks of a report, deduplicated and in reading order.
 *
 * The reader surface has no `/documents/{id}/blocks` endpoint to list the Document IR, so the
 * blocks a reader can scope to are exactly the ones the report cites. A document with nothing
 * extracted cites nothing and yields an empty list — which is why the picker renders no
 * affordance at all rather than an empty one.
 */
export function scopableBlocks(citations: readonly unknown[]): readonly BlockScope[] {
  const byRef = new Map<string, BlockScope>();
  for (const citation of citations) {
    const scope = asBlockScope(citation);
    if (scope === null) continue;
    const key = `${scope.page_number}\u0000${scope.block_id}`;
    if (!byRef.has(key)) byRef.set(key, scope);
  }
  return [...byRef.values()].sort(
    (a, b) => a.page_number - b.page_number || a.block_id.localeCompare(b.block_id),
  );
}
