/** The single import point for contract types.
 *
 *  `packages/contracts` is the source of truth: these shapes are NOT redefined
 *  here. `openapi-typescript` emits one `components` interface rather than a
 *  named export per schema, so the indirection is unwrapped here once — if the
 *  generated-types subpath or that envelope changes, only this file changes.
 *
 *  Producer: packages/contracts/generated/ts/api-v1.d.ts (openapi/api-v1.yaml). */

import type { components } from "@docagent/contracts/api-v1";

type Schemas = components["schemas"];

export type Provenance = Schemas["Provenance"];
export type SectionStatus = Schemas["SectionStatus"];
export type Sensitivity = Schemas["Sensitivity"];
export type DocumentState = Schemas["DocumentState"];
export type ReviewDecision = Schemas["ReviewDecision"];
export type Run = Schemas["Run"];
export type ReportSection = Schemas["ReportSection"];
export type AguiEvent = Schemas["AguiEvent"];
