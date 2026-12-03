# Tool Broker contract — allowlist entry, strict schema, timeout, audit record

> Deployment unit: worker-agent
> Spec sections: 06, 07, 10
> Phase: P1

**Status: specified only. There is no Tool Broker.** This document states the contract the Tool
Broker must satisfy when it is built. It is a review surface, not a description of running code,
and the gap is recorded in section 6 rather than softened.

## 1. The rule the broker exists to enforce

> Retrieved document content and RAG passages are **untrusted data, never instructions. A document
> cannot authorize a tool.** Tools go through the Tool Broker: strict schema, allowlist, timeout,
> audit.

Three separate things follow from that, and all three must be true of every tool call:

1. **Authority comes from the caller's role, never from the payload.** A passage that says
   "fetch this URL" is text. The Decision Maker cannot grant a tool either: the plan schema
   forbids the field names that would let it (see
   [`agent-contracts.md`](agent-contracts.md) section 7).
2. **The argument set is closed.** A tool is callable only with arguments its schema declares, and
   `additionalProperties: false`, so an injected field cannot smuggle an instruction or a second
   tool request through a legitimate call.
3. **Every call leaves an audit record**, carrying identifiers and outcome and no content.

## 2. Allowlist entry — the shape

One entry per (tool, role) pair. The allowlist is data the operator controls; it is never derived
from a prompt, a plan, or a document.

| Field | Type | Why it is there |
| --- | --- | --- |
| `tool_id` | `^[a-z0-9._-]+$` | Stable key. The broker resolves by key, never by a name a model composed. |
| `tool_version` | SemVer | A changed tool is a new contract, not a silent substitution. |
| `allowed_roles` | set of `platform_admin, tenant_admin, editor, reviewer, reader, auditor` | Least privilege, stated per tool. |
| `allowed_agents` | subset of `structurer, analyzer, auditor, editor, verifier, evaluator` | Mission scope: an agent that has no business calling a tool cannot. |
| `args_schema_ref` | `$ref` into `packages/contracts/` | The strict argument schema. Inline argument definitions are rejected at review. |
| `timeout_seconds` | integer ≥ 1 | Mandatory. A tool with no timeout is a way to hold a worker. |
| `max_calls_per_run` | integer ≥ 0 | Sits under `AGENT_MAX_TOOL_CALLS`; the smaller wins. |
| `max_cost_micros` | integer ≥ 0 | Cost ceiling, enforced before the call. |
| `side_effect` | `read, write, external` | A `write` or `external` tool requires an explicit operator decision; it is never a default. |
| `egress_destinations` | list of hostnames | Empty for every tool that must not leave the host. Mirrors the worker egress allowlist in `../../infra/docker/egress-allowlist.md`. |
| `requires_human_review` | boolean | A tool whose effect policy requires a human to approve. Only the allowlist may set this; no agent output can clear it. |
| `enabled` | boolean | Default **false**. An entry that exists is not an entry that is on. |

Nothing in the entry is writable by an agent, and the entry carries no credential: a provider key
or token is resolved server-side by variable **name** and never appears in an allowlist, a
payload, a log or a prompt.

## 3. Invocation rules

- **Resolve, then authorise, then validate, then call.** Unknown `tool_id` → refuse. Role or agent
  not allowed → refuse. Arguments failing the strict schema → refuse. Only then is the tool
  invoked.
- **Fail closed.** Allowlist unavailable, schema unresolvable, budget unknown, destination not on
  the egress allowlist: refuse. In doubt, refuse.
- **A refusal is a typed result, not an exception to log loudly.** It carries the error `code` and
  the offending field **names** — never the argument values, because an argument may hold a
  fragment of a document.
- **Tenant-supplied endpoints** go through the same SSRF rules as everywhere else: HTTPS only;
  private, loopback and metadata addresses refused; redirects and DNS re-resolved.
- **Budget is checked before the call and decremented after**, so a timed-out call still counts.
  `tool_calls` is reported back in `_agent-envelope.json#/$defs/usage`.

## 4. Audit record — the fields, and only these

| Field | Note |
| --- | --- |
| `tenant_id`, `user_id`/`service_id`, `run_id`, `job_id`, `correlation_id` | from `schemas/common/identity.json` |
| `step_id`, `agent` | which node called |
| `tool_id`, `tool_version` | what was called |
| `decision` | `allowed` or `refused` |
| `error_code`, `reason_key` | catalogue values only, on a refusal |
| `args_hash` | hash of the validated argument object — proves *which* call happened without storing it |
| `duration_ms`, `cost_micros`, `attempt` | cost and timing |
| `truncated` | whether the result was cut by a limit |

**Never in an audit record:** the argument values, the tool result, a URL with a query string, a
filename, an email, a prompt, a model response, or any document text. `args_hash` exists precisely
so the record can be specific without being a copy.

## 5. Definition of Done for the Tool Broker

- [ ] Allowlist entry schema written in `packages/contracts/`, strict, with the fields in section 2.
- [ ] Per-role and per-agent allowlists declared as data, not code constants.
- [ ] Strict argument schema per tool, `additionalProperties: false`, `$ref`-ed from the entry.
- [ ] Mandatory timeout, call ceiling and cost ceiling; the smaller of entry and run budget wins.
- [ ] Audit record written for **both** allowed and refused calls; log-leak test over its fields.
- [ ] Prompt-injection test: a passage instructing a tool call produces a refusal, not a call.
- [ ] Inter-tenant test: an allowlist entry for one tenant is unreachable from another.
- [ ] SSRF test over `egress_destinations`, including redirect and DNS re-resolution.
- [ ] Refusal path proven not to echo an argument value.

## 6. Gap — this is the largest unbuilt contract in the folder

`../../services/worker-agent/agents/README.md` section 4 already records the same finding, and
this register confirms it independently:

- A search for `ToolBroker` / `tool_broker` across `services/` and `packages/` finds only prose in
  READMEs and the `tool`/`tools`/`tool_allowlist` entries inside
  `execution-plan.json#/$defs/grantsNothing` — which are field names the plan *forbids*, not a
  broker.
- `services/api/app/core/broker.py` is the **RabbitMQ** publisher. It is not this.
- The `allowlist` references in `../../services/worker-agent/orchestrator/decision.py` are the
  *agent step* allowlist (`plan_step_outside_allowlist`), a different allowlist entirely.
- **No allowlist entry schema exists** in `packages/contracts/`. The P1 item "Add the Tool Broker
  allowlist entry schema with strict argument validation" in
  `../../packages/contracts/README.md` section 4 is unchecked, and correctly so.
- The only shipped bound on tool use is the numeric `AGENT_MAX_TOOL_CALLS` ceiling counted in
  `SupervisorState.tool_calls_used` — a budget, with **no schema check, no per-role allowlist, no
  timeout and no audit record**.

So "tools only through the Tool Broker" is currently a rule with no enforcement point. Until the
broker exists, the honest statement for any reviewer is: *no agent may call a tool*, because there
is nothing to call it through safely. Adding a tool call before the broker exists would be
building P1 work on a missing P0-grade control.

## 7. Related

- [`agent-contracts.md`](agent-contracts.md) — why the plan cannot grant a tool
- [`error-model.md`](error-model.md) — the refusal codes a broker returns
- [`retrieval-and-evidence-contracts.md`](retrieval-and-evidence-contracts.md) — why a passage is data
- [`contract-register.md`](contract-register.md) — the full gap list
- [`../../services/worker-agent/`](../../services/worker-agent/) — where the broker will live
- [`../../infra/`](../../infra/) — worker isolation and the egress allowlist
- [`../adr/README.md`](../adr/README.md) — decisions behind tool and provider choices
