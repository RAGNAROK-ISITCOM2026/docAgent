import type { RunStep, StepState } from "@/lib/agui";

/**
 * The agent graph, as `services/worker-agent/orchestrator` declares it.
 *
 * Nothing here is invented. The thirteen names are the keys of `orchestrator/nodes.py`'s
 * `NODE_REGISTRY`, in that file's own order; the three workflow names are
 * `orchestrator/decision.py`'s `WorkflowName`; each workflow's steps are its entry in
 * `WORKFLOW_STEPS`. `tests/agents-pipeline.test.ts` reads both Python files off disk and fails
 * on any drift, the same way `tests/audit-contracts.test.ts` pins the finding enums — this is a
 * *description* of a service this app does not own, so the only thing that keeps it true is a
 * gate that re-reads the source.
 *
 * Two distinctions the panel renders, because they are the point of the graph:
 *
 *  - **plan step vs structural node.** Ten of the thirteen are `WorkflowStep` members, which a
 *    plan may select. Three are not: `refine_section_evidence` and `plan_section_evidence` are
 *    documented in `nodes.py` as "structural, not a plan step", and `review_gate` is a
 *    "structural terminal node of the graph". The Decision Maker cannot drop them, which is
 *    what stops a tampered plan from removing the human review gate.
 *  - **contracted agent vs orchestrator port.** Exactly five modules under
 *    `services/worker-agent/agents/` declare a `role=AgentRole.…` — retriever, analyzer,
 *    auditor, editor, verifier — and the gate halts for a `human_reviewer`. Every other node is
 *    the orchestrator calling a port. That is why `subject_report` runs with no contracted
 *    agent at all, and why claiming a role for `select_structure` or `render_report` would be
 *    a role this repository does not assign to them.
 */

/** The roles that actually run a node of this graph. `AgentRole` has nine members; the three
 *  not named here (`ingestion_ocr`, `structurer_export`, `evaluator`) run no node of it. */
export const AGENT_ROLES = [
  "retriever",
  "analyzer",
  "auditor",
  "editor",
  "verifier",
  "human_reviewer",
] as const;

export type AgentRoleName = (typeof AGENT_ROLES)[number];

/** A step a plan may contain, or a node the graph imposes. */
export type NodeKind = "plan" | "structural";

export type PipelineNode = {
  readonly name: string;
  readonly kind: NodeKind;
  /** `null` means no contracted agent runs: the orchestrator does the work through a port. */
  readonly role: AgentRoleName | null;
};

/** `NODE_REGISTRY`, in its declared order. */
export const PIPELINE_NODES: readonly PipelineNode[] = [
  { name: "analyse_subject", kind: "plan", role: null },
  { name: "retrieve", kind: "plan", role: null },
  { name: "retrieve_evidence", kind: "plan", role: "retriever" },
  { name: "profile_evidence", kind: "plan", role: null },
  { name: "select_structure", kind: "plan", role: null },
  { name: "extract_claims", kind: "plan", role: "analyzer" },
  { name: "audit_claims", kind: "plan", role: "auditor" },
  { name: "write_sections", kind: "plan", role: "editor" },
  { name: "verify_sections", kind: "plan", role: "verifier" },
  { name: "refine_section_evidence", kind: "structural", role: null },
  { name: "plan_section_evidence", kind: "structural", role: null },
  { name: "render_report", kind: "plan", role: null },
  { name: "review_gate", kind: "structural", role: "human_reviewer" },
];

/** `WorkflowName`. Three, and a name outside the enum cannot be planned. */
export const WORKFLOW_NAMES = ["subject_report", "cited_analysis", "evidence_audit"] as const;

export type WorkflowName = (typeof WORKFLOW_NAMES)[number];

/** `WORKFLOW_STEPS`, each in canonical `STEP_ORDER`. Structural nodes are absent by
 *  construction: they are not steps, so no workflow lists them. */
export const WORKFLOW_STEPS: Readonly<Record<WorkflowName, readonly string[]>> = {
  subject_report: [
    "analyse_subject",
    "retrieve",
    "profile_evidence",
    "select_structure",
    "render_report",
  ],
  cited_analysis: [
    "analyse_subject",
    "retrieve_evidence",
    "profile_evidence",
    "select_structure",
    "extract_claims",
    "write_sections",
    "verify_sections",
    "render_report",
  ],
  evidence_audit: [
    "analyse_subject",
    "retrieve_evidence",
    "profile_evidence",
    "select_structure",
    "extract_claims",
    "audit_claims",
    "write_sections",
    "verify_sections",
    "render_report",
  ],
};

const NODE_BY_NAME = new Map(PIPELINE_NODES.map((node) => [node.name, node]));

/** The contracted agents a workflow runs, in the order its steps run them. Empty for
 *  `subject_report`, which is what that workflow's own docstring states. */
export function workflowAgents(workflow: WorkflowName): readonly AgentRoleName[] {
  const roles: AgentRoleName[] = [];
  for (const step of WORKFLOW_STEPS[workflow]) {
    const role = NODE_BY_NAME.get(step)?.role;
    if (role != null && !roles.includes(role)) roles.push(role);
  }
  return roles;
}

/**
 * What the panel is allowed to say about one node during a run.
 *
 * `not_reported` is the honest default, and it is **not** `pending`. The AG-UI contract does not
 * promise one frame per node — `applyAguiFrame` only ever writes `running`, `finished` or
 * `failed`, and only for a `step_id` a frame actually carried — so a node the stream never
 * mentioned is a node this app knows nothing about. Rendering it as "pending" would be a
 * progress claim nobody made.
 */
export type NodeRunState = StepState | "not_reported";

export const NODE_RUN_STATES: readonly NodeRunState[] = [
  "pending",
  "running",
  "finished",
  "failed",
  "not_reported",
];

/**
 * A step id is `^[a-z0-9_-]+$` in `schemas/agui-event.json`, and the worker spells one step both
 * ways: `AgentStepReport(step="audit_claims")` against
 * `_step_context(state, "retrieve-evidence")`. Folding `-` onto `_` matches one identifier
 * written twice; it infers no state and it maps no step onto a different node.
 */
export function normaliseStepId(stepId: string): string {
  return stepId.toLowerCase().replaceAll("-", "_");
}

export type RunOverlay = {
  /** Only nodes the stream actually reported. Absence renders as `not_reported`. */
  readonly byNode: ReadonlyMap<string, StepState>;
  /** Reported step ids that are not nodes of this graph, disclosed rather than dropped. */
  readonly unmapped: readonly string[];
};

export const EMPTY_OVERLAY: RunOverlay = { byNode: new Map(), unmapped: [] };

/**
 * Projects the stream's steps onto the graph.
 *
 * A later frame for the same node replaces an earlier one, because `RunView.steps` is in the
 * order the frames arrived and the last state is the current one. A reported step matching no
 * node is kept in `unmapped`: the run really did report it, and hiding it would make this panel
 * quieter than the stream it claims to reflect.
 */
export function overlayRunSteps(steps: readonly RunStep[]): RunOverlay {
  const byNode = new Map<string, StepState>();
  const unmapped: string[] = [];
  for (const step of steps) {
    const name = normaliseStepId(step.id);
    if (NODE_BY_NAME.has(name)) byNode.set(name, step.state);
    else if (!unmapped.includes(step.id)) unmapped.push(step.id);
  }
  return { byNode, unmapped };
}

/** The state to render for one node. A `null` overlay means no run, so no state at all. */
export function nodeRunState(overlay: RunOverlay | null, name: string): NodeRunState | null {
  if (overlay === null) return null;
  return overlay.byNode.get(name) ?? "not_reported";
}
