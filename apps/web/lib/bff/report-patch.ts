import type { ReportPatchRequest, ReportRestoreRequest } from "../contracts";
import type { Role } from "../session";

/** `CatalogueKey` in api-v1.yaml: a key, never free text, so no excerpt can reach the journal. */
export const CATALOGUE_KEY = /^[a-z0-9._]{1,128}$/;
/** `SectionId` in api-v1.yaml. */
const SECTION_ID = /^[A-Za-z0-9_.:-]{1,64}$/;
const MAX_DECISIONS = 64;
const MAX_NOTE = 1000;

/** The roles `jobs/patches.py` lets decide on a section. The API re-decides; this only spares it
 *  a request that cannot succeed. */
export const DECIDING_ROLES: readonly Role[] = ["editor", "reviewer", "tenant_admin"];

function isVersion(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 1;
}

function isKey(value: unknown): value is string {
  return typeof value === "string" && CATALOGUE_KEY.test(value);
}

function noteOf(value: unknown): { note?: string } {
  // The reviewer's own words: forwarded, stored by the API, never logged here.
  return typeof value === "string" && value.length > 0 && value.length <= MAX_NOTE
    ? { note: value }
    : {};
}

/**
 * Rebuilds a patch body from an untrusted one, field by field. Anything outside the contract
 * vocabulary (a `body`, a `citations`, a free-text reason) is dropped by construction, and a
 * malformed decision refuses the whole patch rather than being skipped: a silently dropped
 * decision is a reviewer who believes they rejected something that is still in the export.
 */
export function parsePatchBody(input: Record<string, unknown>): ReportPatchRequest | null {
  const baseVersion = input["base_version"];
  const reasonKey = input["reason_key"];
  const decisions = input["decisions"];
  if (!isVersion(baseVersion) || !isKey(reasonKey) || !Array.isArray(decisions)) return null;
  if (decisions.length === 0 || decisions.length > MAX_DECISIONS) return null;

  const seen = new Set<string>();
  const parsed: ReportPatchRequest["decisions"] = [];
  for (const raw of decisions) {
    if (typeof raw !== "object" || raw === null) return null;
    const item = raw as Record<string, unknown>;
    const sectionId = item["section_id"];
    const decision = item["decision"];
    const itemKey = item["reason_key"];
    if (typeof sectionId !== "string" || !SECTION_ID.test(sectionId) || seen.has(sectionId)) {
      return null;
    }
    if (decision !== "accepted" && decision !== "rejected") return null;
    if (!isKey(itemKey)) return null;
    seen.add(sectionId);
    parsed.push({ section_id: sectionId, decision, reason_key: itemKey, ...noteOf(item["note"]) });
  }
  return {
    base_version: baseVersion,
    decisions: parsed,
    reason_key: reasonKey,
    ...noteOf(input["note"]),
  };
}

export function parseRestoreBody(input: Record<string, unknown>): ReportRestoreRequest | null {
  const target = input["target_version"];
  const reasonKey = input["reason_key"];
  if (!isVersion(target) || !isKey(reasonKey)) return null;
  return { target_version: target, reason_key: reasonKey, ...noteOf(input["note"]) };
}
