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
 *  Only what this app renders is re-exported — `EvidenceCard` arrives with the RAG surface in
 *  P2. `RunProgress` is renamed so it does not collide with `components/runs/RunProgressPanel`,
 *  which wires it to the event stream.
 */
export {
  CitationLink,
  DiffView,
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
  ReviewReasonOption,
  RunState,
  RunStep,
  RunStepState,
} from "@/ds";
