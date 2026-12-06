# 0004 - Report editor (patch, restore, versions) and the findings envelope
Date: 2026-12-05
Reviewer: Pending independent maintainer review; not yet approved
Verdict: MINOR
VERSION: 1.3.0 -> 1.4.0

## What changed

- Added `POST /reports/{run_id}/patch`, `POST /reports/{run_id}/restore`,
  `GET /reports/{run_id}/versions` and `GET /reports/{run_id}/versions/{version}`, with
  `ReportPatchRequest`, `BlockPatch`, `ReportRestoreRequest`, `BlockDecisionState`,
  `ReportVersion`, `ReportVersionSummary`, `ReportHistory` and the `BlockDecision` /
  `ReportVersionOrigin` enums.
- Added `GET /runs/{run_id}/findings` with `FindingPage` (items are `schemas/finding.json`) and
  `FindingCounts`.
- Added optional `ReportSection.required` (boolean, default `false`).

## Why

All five operations were already served by `services/api/app/jobs/patches.py` and
`services/api/app/jobs/findings.py` and excused in the model-drift test as "declaration requested
of the LEAD". Without the declaration the web editor had no generated type to submit decisions
against and saved nothing, and the Audit Center hand-wrote the findings shape. `required` lets the
export path state which sections a template requires instead of inventing it.

## Compatibility

MINOR under `packages/contracts/README.md` section 5: new operations and schemas plus one optional
field with a default. No existing field is removed, narrowed or made required.

## Consumers checked

- `services/api/app/jobs/patches.py`, `jobs/findings.py`, `jobs/schemas.py` implement the shapes;
  `services/api/tests/contracts/test_contract_model_drift.py` now compares the nine models instead
  of excusing them.
- `apps/web/lib/contracts.ts` re-exports the generated types; the editor (`PatchWorkbench`), the
  BFF patch/restore routes and the Audit Center consume them.

## Privacy and security review

The patch vocabulary has no text or citation field: a reviewer chooses accept/reject and a
catalogue key, so no reviewer can invent support. `note` and `decided_by` are personal data;
`note` is never logged (repr-hidden in the model) and both are registered in
`packages/db/schema/retention.md` and `erasure.md` with migration
`0021_report_version_attribution`. Every operation checks the run ACL before the read and
re-checks the stored version's run on the result.
