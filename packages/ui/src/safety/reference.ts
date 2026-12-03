/** Evidence is identified by a document reference, never by a filename.
 *  A filename is user-supplied content and personal data; the stable identity of
 *  a cited passage is document_id + version_id + page + block. */

import type { Provenance } from "../contracts.js";

/** Keeps the id short enough to read without becoming ambiguous in a page. */
const SHORT_LENGTH = 8;

export const shortId = (id: string): string =>
  id.length <= SHORT_LENGTH + 1 ? id : `${id.slice(0, SHORT_LENGTH)}…`;

/** `doc:ab12cd34 v:ef56` - stable, opaque, safe to print. */
export const formatDocumentRef = (p: Pick<Provenance, "document_id" | "version_id">): string =>
  `doc:${shortId(p.document_id)} v:${shortId(p.version_id)}`;

/** `p.12 / b:blk-7` - the locator a reviewer needs to find the passage again. */
export const formatLocator = (p: Pick<Provenance, "page_number" | "block_id">): string =>
  `p.${p.page_number} / b:${shortId(p.block_id)}`;

/** The full printable reference, used by print styles via `data-print-ref`. */
export const formatFullRef = (p: Provenance): string =>
  `${formatDocumentRef(p)} ${formatLocator(p)}`;

/** The sha256 prefix, so a reviewer can tell two versions apart at a glance. */
export const formatSourceHash = (sourceHash: string): string =>
  sourceHash.startsWith("sha256:") ? sourceHash.slice(7, 7 + 12) : sourceHash.slice(0, 12);

/** Provenance is part of the contract, not a nice-to-have: a citation without a
 *  page and a block cannot be verified, so the component refuses to render it. */
export function isCitable(p: Provenance | null | undefined): p is Provenance {
  return (
    p != null &&
    typeof p.document_id === "string" && p.document_id.length > 0 &&
    typeof p.version_id === "string" && p.version_id.length > 0 &&
    Number.isInteger(p.page_number) && p.page_number >= 1 &&
    typeof p.block_id === "string" && p.block_id.length > 0
  );
}
