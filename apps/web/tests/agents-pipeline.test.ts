import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import {
  AGENT_ROLES,
  NODE_RUN_STATES,
  PIPELINE_NODES,
  WORKFLOW_NAMES,
  WORKFLOW_STEPS,
  nodeRunState,
  normaliseStepId,
  overlayRunSteps,
  workflowAgents,
} from "../components/agents/pipeline.ts";
import type { RunStep } from "../lib/agui.ts";

/**
 * The agent panel describes a service this app does not own.
 *
 * `components/agents/pipeline.ts` is a hand-written copy of `NODE_REGISTRY`, `WorkflowName` and
 * `WORKFLOW_STEPS`. A copy with no gate rots silently, and the failure mode is the worst one
 * this surface has: a panel that keeps confidently describing a graph the worker no longer runs.
 * So this file does what `tests/audit-contracts.test.ts` does for the finding enums — reads the
 * authority off disk and asserts exact equality. A fourteenth node fails here rather than going
 * missing from a reviewer's screen.
 *
 * The parsing is deliberately narrow: each helper extracts one named block and the identifiers
 * inside it, and every helper asserts it found something, so a renamed symbol fails loudly
 * instead of yielding an empty set that trivially matches an empty expectation.
 */

const WORKER = new URL("../../../services/worker-agent/", import.meta.url);

function source(file: string): string {
  return readFileSync(new URL(file, WORKER), "utf8");
}

const NODES_PY = source("orchestrator/nodes.py");
const DECISION_PY = source("orchestrator/decision.py");

/** The body of a `NAME … = {` / `= (` declaration, up to its closing token at column 0. */
function block(src: string, declaration: string, close: "}" | ")" | "\n"): string {
  const start = src.indexOf(declaration);
  expect(start, `${declaration} not found — the symbol was renamed`).toBeGreaterThanOrEqual(0);
  if (close === "\n") {
    // A class body: up to the first blank-line-separated dedent.
    const end = src.indexOf("\n\n\n", start);
    return src.slice(start, end > start ? end : undefined);
  }
  const open = src.indexOf(close === "}" ? "{" : "(", start);
  const end = src.indexOf(`\n${close}`, open);
  expect(end, `${declaration} is not closed at column 0`).toBeGreaterThan(open);
  return src.slice(open, end);
}

/** Module-level `NAME = "value"` constants, so `NODE_REGISTRY`'s symbolic keys resolve. */
function stringConstants(src: string): ReadonlyMap<string, string> {
  const found = new Map<string, string>();
  for (const match of src.matchAll(/^([A-Z][A-Z0-9_]*)\s*=\s*"([a-z0-9_]+)"$/gm)) {
    found.set(match[1]!, match[2]!);
  }
  return found;
}

/** `NODE_REGISTRY`'s keys in declared order: `"literal":` or `SYMBOL:` resolved to its value. */
function nodeRegistryKeys(): readonly string[] {
  const body = block(NODES_PY, "NODE_REGISTRY: Mapping[str, Node] = {", "}");
  const constants = stringConstants(NODES_PY);
  const keys: string[] = [];
  for (const line of body.split("\n")) {
    const literal = /^\s*"([a-z0-9_]+)":/.exec(line);
    if (literal) {
      keys.push(literal[1]!);
      continue;
    }
    const symbol = /^\s*([A-Z][A-Z0-9_]*):/.exec(line);
    if (symbol === null) continue;
    const resolved = constants.get(symbol[1]!);
    expect(resolved, `${symbol[1]} is a NODE_REGISTRY key with no string constant`).toBeDefined();
    keys.push(resolved!);
  }
  return keys;
}

/** `WorkflowStep.X` identifiers inside a block, lower-cased to their enum values. */
function workflowStepsIn(body: string): readonly string[] {
  return [...body.matchAll(/WorkflowStep\.([A-Z][A-Z0-9_]*)/g)].map((m) => m[1]!.toLowerCase());
}

describe("the node registry", () => {
  test("PIPELINE_NODES is NODE_REGISTRY, same names in the same order", () => {
    const registry = nodeRegistryKeys();
    expect(registry.length).toBe(13);
    expect(PIPELINE_NODES.map((node) => node.name)).toEqual([...registry]);
  });

  test("every node name is unique", () => {
    const names = PIPELINE_NODES.map((node) => node.name);
    expect(new Set(names).size).toBe(names.length);
  });

  test("a plan node is a WorkflowStep and a structural node is not", () => {
    // The distinction the panel renders. `STEP_ORDER` is decision.py's own statement of "every
    // step any workflow may contain", so a node outside it cannot be selected by a plan —
    // which is exactly what makes the review gate impossible for the Decision Maker to drop.
    const order = workflowStepsIn(
      block(DECISION_PY, "STEP_ORDER: tuple[WorkflowStep, ...] = (", ")"),
    );
    expect(order.length).toBe(10);
    for (const node of PIPELINE_NODES) {
      expect(order.includes(node.name), `${node.name} is declared ${node.kind}`).toBe(
        node.kind === "plan",
      );
    }
  });

  test("review_gate is structural, and it is the last node", () => {
    // Pinned on its own because it is the one the whole policy rests on: `nodes.py` calls it a
    // "structural terminal node of the graph", and a panel showing it as a droppable step would
    // be describing a pipeline where a human review can be planned away.
    const gate = PIPELINE_NODES.at(-1);
    expect(gate?.name).toBe("review_gate");
    expect(gate?.kind).toBe("structural");
    expect(NODES_PY).toContain("it never approves on anyone's behalf");
  });

  test("only roles whose agent module declares one are claimed", () => {
    const contract = source("agents/base/contract.py");
    const declared = new Set(
      [...block(contract, "class AgentRole(StrEnum):", "\n").matchAll(/"([a-z_]+)"/g)].map(
        (m) => m[1]!,
      ),
    );
    expect(declared.size).toBe(9);
    for (const role of AGENT_ROLES) {
      expect(declared.has(role), `${role} is not an AgentRole`).toBe(true);
    }
    // A node may only claim a role whose own module declares `role=AgentRole.…`, plus the
    // reviewer the gate halts for. Everything else is the orchestrator calling a port, and
    // claiming otherwise would assign this repository a role it does not assign itself.
    const contracted = new Set(
      ["analyzer", "auditor", "editor", "retriever", "verifier"].filter((role) =>
        source(`agents/${role}.py`).includes("role=AgentRole."),
      ),
    );
    expect(contracted.size).toBe(5);
    const claimed = PIPELINE_NODES.map((node) => node.role).filter((role) => role !== null);
    expect([...new Set(claimed)].sort()).toEqual([...contracted, "human_reviewer"].sort());
  });
});

describe("the workflows", () => {
  test("WORKFLOW_NAMES is WorkflowName, exactly three", () => {
    const names = [
      ...block(DECISION_PY, "class WorkflowName(StrEnum):", "\n").matchAll(/"([a-z_]+)"/g),
    ].map((m) => m[1]!);
    expect(names.length).toBe(3);
    expect([...WORKFLOW_NAMES].sort()).toEqual([...names].sort());
  });

  test("each workflow's steps are its WORKFLOW_STEPS entry", () => {
    const body = block(DECISION_PY, "WORKFLOW_STEPS: Mapping[WorkflowName, tuple[", "}");
    // SUBJECT_REPORT maps to the named `CANONICAL_STEPS` tuple rather than to an inline one.
    const canonical = workflowStepsIn(
      block(DECISION_PY, "CANONICAL_STEPS: tuple[WorkflowStep, ...] = (", ")"),
    );
    expect(canonical.length).toBe(5);
    expect(WORKFLOW_STEPS.subject_report).toEqual([...canonical]);

    for (const name of ["CITED_ANALYSIS", "EVIDENCE_AUDIT"] as const) {
      const start = body.indexOf(`WorkflowName.${name}: (`);
      expect(start, `WorkflowName.${name} missing from WORKFLOW_STEPS`).toBeGreaterThanOrEqual(0);
      const steps = workflowStepsIn(body.slice(start, body.indexOf("),", start)));
      const key = name.toLowerCase() as "cited_analysis" | "evidence_audit";
      expect(WORKFLOW_STEPS[key]).toEqual([...steps]);
    }
  });

  test("every workflow step is a node of the graph", () => {
    const names = new Set(PIPELINE_NODES.map((node) => node.name));
    for (const workflow of WORKFLOW_NAMES) {
      for (const step of WORKFLOW_STEPS[workflow]) {
        expect(names.has(step), `${workflow} names ${step}, which is not a node`).toBe(true);
      }
    }
  });

  test("subject_report runs no contracted agent; evidence_audit adds the Auditor", () => {
    // Both claims are in the enum's own comments ("No contracted agent runs" / "As above plus
    // the Auditor"), and they are what the panel tells a reader, so the panel derives them from
    // the step lists rather than stating them a second time.
    expect(workflowAgents("subject_report")).toEqual([]);
    expect([...workflowAgents("cited_analysis")]).toEqual([
      "retriever",
      "analyzer",
      "editor",
      "verifier",
    ]);
    expect([...workflowAgents("evidence_audit")]).toEqual([
      "retriever",
      "analyzer",
      "auditor",
      "editor",
      "verifier",
    ]);
  });
});

describe("a run's state is never invented", () => {
  const step = (id: string, state: RunStep["state"]): RunStep => ({ id, state, progress: 0 });

  test("with no run, no node carries a state at all", () => {
    for (const node of PIPELINE_NODES) {
      expect(nodeRunState(null, node.name)).toBeNull();
    }
  });

  test("a node the stream never named is not_reported, never pending", () => {
    const overlay = overlayRunSteps([step("extract_claims", "finished")]);
    expect(nodeRunState(overlay, "extract_claims")).toBe("finished");
    // The defect this pins: `pending` is a claim that the node is queued and will run. The
    // AG-UI contract promises no frame per node, so the only honest word is "not reported".
    expect(nodeRunState(overlay, "verify_sections")).toBe("not_reported");
    expect(nodeRunState(overlay, "verify_sections")).not.toBe("pending");
  });

  test("a dashed step id matches the underscored node it is", () => {
    // `_step_context(state, "retrieve-evidence")` against `NODE_REGISTRY["retrieve_evidence"]`.
    expect(normaliseStepId("retrieve-evidence")).toBe("retrieve_evidence");
    const overlay = overlayRunSteps([step("retrieve-evidence", "running")]);
    expect(nodeRunState(overlay, "retrieve_evidence")).toBe("running");
    expect(overlay.unmapped).toEqual([]);
  });

  test("a later frame for one node replaces the earlier one", () => {
    const overlay = overlayRunSteps([
      step("write_sections", "running"),
      step("write_sections", "failed"),
    ]);
    expect(nodeRunState(overlay, "write_sections")).toBe("failed");
  });

  test("a reported step that is not a node is disclosed, not dropped", () => {
    // `realtime/execution.py` emits `review_approved`, `review_rejected`, `run_accepted`, and
    // `internal_v1.py` emits `ocr` — real steps of a real run that are not nodes of this graph.
    // Swallowing them would make the panel quieter than the stream it claims to reflect.
    const overlay = overlayRunSteps([step("review_approved", "finished"), step("ocr", "finished")]);
    expect(overlay.byNode.size).toBe(0);
    expect(overlay.unmapped).toEqual(["review_approved", "ocr"]);
  });

  test("the state vocabulary is closed", () => {
    expect([...NODE_RUN_STATES].sort()).toEqual([
      "failed",
      "finished",
      "not_reported",
      "pending",
      "running",
    ]);
  });
});

describe("the panel renders no document content and starts nothing", () => {
  const files = ["pipeline.ts", "PipelineList.tsx", "LiveRunPipeline.tsx", "AgentPanel.tsx"];

  function agentSource(file: string): string {
    return readFileSync(new URL(`../components/agents/${file}`, import.meta.url), "utf8");
  }

  test("nothing in the panel reads a section body, a hash or a subject", () => {
    // The panel describes the pipeline, not the document. It is handed `Run` and nothing else,
    // so a read of document-derived text here would be a new content path on a surface whose
    // whole point is that it carries none.
    //
    // Matched on a *dereference* rather than on the substring `.body`: `PipelineList` composes
    // the catalogue key `agents.node.<name>.body`, which is a key and not a payload read, and a
    // gate that cannot tell the two apart would have to be deleted the first time it fired.
    const CONTENT_READ =
      /\b(?:section|report|baseline|current|document|data|pack|claim)s?(?:\.\w+)*\.(?:body|text|title|sections|citations)\b|\bcontent_hash\b|\bfile\.name\b|\bsubject_text\b/;
    for (const file of files) {
      const offending = agentSource(file)
        .split("\n")
        .filter((line) => CONTENT_READ.test(line));
      expect(offending, `${file} reads document-derived content`).toEqual([]);
    }
  });

  test("the panel issues no write and offers no control", () => {
    // The stream is subscribed through `useRunStream`, which owns the one EventSource. A fetch
    // or a form here would be this surface starting work it does not own — and a button that
    // could not act is the thing this codebase refuses outright.
    for (const file of files) {
      const src = agentSource(file);
      for (const forbidden of ["fetch(", "<form", "<button", "new EventSource"]) {
        expect(src.includes(forbidden), `${file} contains ${forbidden}`).toBe(false);
      }
    }
  });

  test("no node is animated", () => {
    // `motion-live`, `motion-skeleton` and `motion-grow-*` all say "work is happening". None may
    // be attached to a node: with no run there is no work, and even during a run the panel only
    // knows the states it was actually sent.
    for (const file of files) {
      const src = agentSource(file);
      for (const forbidden of ["motion-live", "motion-skeleton", "motion-grow"]) {
        expect(src.includes(forbidden), `${file} animates with ${forbidden}`).toBe(false);
      }
    }
  });
});
