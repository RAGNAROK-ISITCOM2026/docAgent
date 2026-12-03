/** The single import point for the design system, which now lives in `ds/` inside this app
 *  rather than in a separate workspace package.
 *
 *  `packages/ui` owns the visual language; nothing is restyled here. Re-exporting through one
 *  file keeps a change to that package's exports map down to one file, and makes an accidental
 *  local re-implementation visible in review.
 *
 *  The package publishes no primitives (no Button, Input, Table) and that is the intended
 *  division: a primitive would be a second opinion about a native control. Surfaces use plain
 *  semantic HTML, styled by the package's own tokens and `base.css`.
 *
 *  Every component `ds/` exports is re-exported here, including ones no surface renders yet.
 *  This barrel used to list only what was rendered, which left `EvidenceCard` built, styled and
 *  gated but unreachable — a component nothing can import is a component nobody can test, and
 *  the omission read as an absence rather than as a deferral. The RAG Workspace that will render
 *  `EvidenceCard` is still P2 and still unbuilt; the component being importable is not a claim
 *  that the surface exists. `tests/ds-conventions.test.ts` holds the two in step.
 *
 *  `RunProgress` is renamed so it does not collide with `components/runs/RunProgressPanel`,
 *  which wires it to the event stream.
 */
export {
  CitationLink,
  DiffView,
  EvidenceCard,
  I18nProvider,
  QuarantineBanner,
  RunProgress as RunProgressTimeline,
  ReviewActions,
  SectionStatusBadge,
  SensitivityTag,
  uiMessageKeys,
} from "@/ds";

export type {
  CitationTarget,
  DiffBlock,
  DiffChange,
  EvidenceCardProps,
  ReviewReasonOption,
  RunState,
  RunStep,
  RunStepState,
} from "@/ds";
