# agents — the bounded agent runtime and its execution contracts

> Deployment unit: worker-agent
> Spec sections: 06, 07, 08, 08A-E/H, 13
> Phase: P1

## 1. Responsibility

An agent here is not a generic chatbot. It is an actor bounded by a precise role, an input/output
contract, an allowlist of tools, a budget and a stop condition. This folder holds those contracts,
the prompt templates, the output validators and the per-agent limits. The graph that dispatches
them lives in `../orchestrator/`.

**Owns**
- One module per agent: contract, prompt template, output schema, validator, limits.
- The shared agent contract template and the base runtime (context assembly, retries, stop).
- Context bounding: what is allowed into the prompt, how much, and from where.
- Tool Broker allowlist declarations per agent role.
- The Human Reviewer integration point: what is handed to a person and what comes back.

**Does not own**
- Graph shape, plan, fan-out, checkpoints — `../orchestrator/`.
- Retrieval mechanics, chunking, vectors — `../rag/`.
- Artefact rendering and signed links — `../export/`.
- Provider choice, keys, budgets per provider — `../../api/app/llm/`.
- Approval permission checks and audit storage — `../../api/app/policy/`.
- Any mutation of an original document — `../../api/app/privacy/` only.

## 2. Structure

Shipped today — the shared base, five of the ten contracted agents, and the structure selector:

```
agents/
  base/
    contract.py            # AgentRole, the five mandatory fields, Claim/Finding, clamp, registry
    runtime.py             # run_agent: clamp, deadline, bounded retry, output + provenance recheck
    context.py             # context budget: 60 blocks / 24 chunks / 1200 chars, TruncationReport
    untrusted.py           # UntrustedText, neutralise, quote_excerpt, evidence_block
    tools.py               # the Tool Broker: allowlist, schema, authorization, budget, timeout
    errors.py              # the typed agent errors; codes reach the API envelope verbatim
    tests/                 # 333 tests: test_tools / test_untrusted / test_contract /
                           #            test_runtime / test_context
  analyzer.py              # atomic claims, three-way support split, total coverage
  retriever.py             # Evidence Pack request, ACL before and after, abstains when empty
  auditor.py               # typed findings, named ruleset, absence-is-not-falsehood
  editor.py                # one section from claims, every sentence cited, original untouched
  verifier.py              # one verdict per claim, demotion only
  agent_tests/             # 255 tests, one module per agent
  structurer/              # report-structure selection -- see structurer/README.md
    subject.py  selector.py  adapt.py  templates/  lexicons/
    tests/                 # 596 tests, all passing
```

`agents/structurer/` answers "what shape should this report have?" from the user's subject and
*evidence statistics only*. It is **not** the "Structurer / Export Agent" of §3, which converts
validated facts into a schema-conformant artifact payload. That one **does exist** — it is
`../export/` (`build_export_document`, `assert_export_allowed`, the renderers, the manifest) —
and it is deliberately not an `AgentContract`. The naming collision is a real trap; the table at
the end of this section resolves it.

**What the 588 tests under `base/tests/` and `agent_tests/` actually prove.** They were added in
one pass (2026-12-03) against code that until then had zero assertions anywhere. The
load-bearing ones were mutation-checked — deleting the control turns them red:

| control | mutant applied | result |
|---|---|---|
| contract allowlist gate | `if name not in allowed` → `if False` | red |
| server-side role gate | `if role not in spec.roles` → `if False` | red |
| post-return timeout re-check | `if elapsed > timeout*1000` → `if False` | red |
| budget pre-charge | `budget.charge()` → `pass` | 5 red |
| argument validation | `validate_arguments(...)` → `pass` | 6 red |
| audit redaction | audit values instead of key names | 39 red |
| `UntrustedText.__format__` | return the raw text | 3 red |
| review floor | `policy_requires or agent_raised` → `agent_raised` | 5 red |
| absence-is-not-falsehood | drop the all-`MISSING` guard | 8 red |
| `NON_RETRYABLE` | `except NON_RETRYABLE` → `except ()` | 7 red |
| Analyzer fabricated-citation refusal | drop `assert_citations_are_supplied` | 4 red |
| Retriever abstention | refusal → empty `success()` | 3 red |
| contradiction override | `contradiction if ... else best` → `best` | 2 red |
| checker reason derivation | `_CHECKER_REASON[verdict]` → `REASON_PARTIAL_MATCH` | 2 red |
| role-registration ledger | add a tenth `AgentRole` | 1 red |

Three mutants stayed **green**, reported here rather than papered over, because each is an
*equivalent* mutant — the property is held by a second layer:

- Removing the explicit `BIDI_CONTROLS` branch in `neutralise` changes nothing: all eleven are
  Unicode category `Cf` and are therefore already dropped by the `isprintable()` fallback. The
  redundancy is deliberate and is now pinned by
  `test_every_declared_bidi_control_is_also_caught_by_the_printability_rule`.
- Removing the `assert_no_promotion` *call site* in `verify` changes nothing: `_demote(current,
  prior, ...)` already clamps every verdict to the claim's prior rank, so the computation cannot
  produce a promotion for the guard to catch. The guard itself is tested directly.
- Removing `assert_tenant_isolation(kept, ctx)` from `retrieve_evidence` changes nothing:
  `rag/retrieval.py:86` already checked the raw candidate set and budgeting only removes chunks.
  Both are defence in depth; neither is independently observable while the other holds.

**The dropped-contradiction defect is fixed (2026-12-03).** `verify` used to seed its
best-of-citations loop at `Verdict.UNSUPPORTED` and replace it only on a *strictly higher* rank,
so a `SupportCheckPort` returning `contradicted` (the lowest rank) was discarded: a newly
detected contradiction reached neither `counts.contradicted` nor the review flag.

It had been recorded as an open semantics decision for the P3 NLI owner. It was not one, for
three reasons. The module's own contract already says the verifier may demote "anything to
contradicted"; `REASON_CONTRADICTED` was defined and never referenced, so the path had been
designed and never wired; and the only consequence of the behaviour was **a human review that
policy demands not being demanded**, which is the one direction the review rules do not allow.

The fix is not a rank tweak. A contradiction is a *finding*, not a weak degree of support, so it
no longer takes part in the best-of reduction at all: if any cited passage contradicts the
statement, that verdict stands even when another passage supports it verbatim. Two sources
disagreeing is precisely what a person has to adjudicate, and a max-of reduction reported the
agreeable passage and hid the conflict. `contradicted` is absorbing, so the loop stops at the
first one instead of paying an NLI for calls that cannot change the answer.

**`_match` still never returns `contradicted`, deliberately.** Token overlap cannot distinguish
"this passage denies the statement" from "this passage does not mention it", and calling the
second a contradiction would turn absence of evidence into proof of falsehood. Asserting a
contradiction therefore remains the exclusive privilege of an injected `SupportCheckPort`, which
is where the P3 semantics decision actually belongs. Pinned by
`test_the_builtin_matcher_never_invents_a_contradiction`.

This adopts no NLI model and so does not touch the gate in
[`../../../docs/adr/0016-nli-deferred.md`](../../../docs/adr/0016-nli-deferred.md): no new
dependency, no weights, no added resident memory. It satisfies two of that gate's conditions in
advance — neutral cannot become a contradiction (item 4), and a contradiction raises review
rather than removing it (item 5).

Two smaller things fell out of it: every checker verdict used to be labelled
`REASON_PARTIAL_MATCH` — including a verbatim match and a contradiction — so the reason key is
now derived from the verdict via `_CHECKER_REASON`; and **no production call site passes a
`checker` today**, so the corrected branch is currently unreachable in production and the change
carries no behavioural risk to a live run. Five tests replace the one that pinned the defect,
and both controls were mutation-checked (restoring the max-of reduction, and restoring the
borrowed reason key, each turn two of them red).

Still specified, not built:

```
agents/
  prompts/
    *.md                   # versioned prompt templates, no personal data
  schemas/
    *.json                 # output JSON Schemas, versioned with the agent
```

### The four roles that will never be modules here, and why

`AgentRole` declares nine actors and five call `register_agent()`. That gap used to be listed
above as four missing files. It is not a backlog: **three of the four must not be bounded by an
`AgentContract`, and the fourth already enforces more than the agent runtime would.** An empty
contract would add a registry entry no `run_agent` call site could use, and in one case a
mechanism able to discard a human decision.

| Role | Where it actually lives | Why a contract would be wrong |
| --- | --- | --- |
| `INGESTION_OCR` | `services/worker-ocr/` | A different deployment unit. `worker_ocr` is not importable from here at all, so a contract would name an actor this process cannot execute; giving it one means importing the OCR stack or making an agent a network microservice (CLAUDE.md §1). Its "tools" — S3, native PDF extraction, the OCR model — are the worker's own capabilities, not broker-mediated choices. The Tool Broker exists to stop a *prompted* actor picking an unauthorized tool; OCR picks nothing. |
| `STRUCTURER_EXPORT` | `../export/` | Deterministic: no prompt, no tokens, no model, no tool call, and a failure is a refusal rather than a retry. Its spec tools are Pydantic validation (in-process type checking, not a broker tool) and VersityGW — **an object-store credential, which §1 says no agent holds.** `export.jobs` holds that port outside the agent plane. `assert_export_allowed` proves ACL before assembly *and* on the assembled result, and an export without citations is refused with no flag to disable; those are stronger controls than `run_agent`'s clamp, which bounds four things an export does not consume. |
| `EVALUATOR` | `../../../evaluation/harness/` | Offline, standard-library only, reads recorded traces from JSONL, aggregates behind a minimum population, and every output field passes `assert_no_free_text`. It holds no `RequestContext`, therefore no tenant content access — which is exactly what stops a score it produces from reaching into a live run and lowering a review. In-graph it would need the content it is designed not to see, and a global score would sit on the path of a decision policy assigns to a human. |
| `HUMAN_REVIEWER` | `../orchestrator/` `review_gate` + the approval route | **A person takes no deadline.** `ContractLimits.timeout_seconds` is required and `ge=1` — there is no value meaning "as long as the person needs" — and `run_agent` re-checks the deadline *after* the handler returns, so a late result is discarded. Modelling a reviewer this way builds a mechanism that throws away a human decision for arriving late, precisely the review-removal CLAUDE.md §2 and ADR 0013 forbid. `max_attempts` is likewise capped at 5, and asking a person again is not a retry. |

Each row is a checked invariant, not a claim: `base/tests/test_role_registration.py` (18 tests)
asserts every declared role is either registered or recorded here with a reason, that the four
fail closed on lookup, that no module under `agents/` imports `worker_ocr` or the evaluation
harness, and that nothing under `../export/` calls `register_agent(`. Add a tenth role without a
decision and it goes red; register one of the four and it goes red.

**The `structurer` naming collision is resolved by this table, not by code.** `agents/structurer/`
keeps its name and its job — choosing a report outline. The spec's §3 "Structurer / Export Agent"
is `../export/`, and it is correctly not an agent. Nothing is renamed, because the shipped
selector's name matches what it does.

`base/contract.py`'s module docstring still points at `agents/tests/test_schema_conformance.py`,
which **does not exist**: nothing here is checked against the generated Pydantic models under
`packages/contracts/generated/`, so the schema/code divergence noted in §4 remains unproven in
either direction.

## 3. Interfaces & contracts

Every agent declares the same five fields. Values below are the spec's contracts.

### Ingestion-OCR Agent
- **Mission** verify the file, extract text and structure, detect insufficient quality.
- **Input** object reference, document metadata, OCR profile.
- **Output** Document IR, pages/blocks, extraction report, provenance.
- **Tools** VersityGW S3, native PDF extraction, LiteParse / OCRia-nano-1.
- **Limits** one worker initially, MIME/size/page caps, source content untrusted.

### Analyzer Agent
- **Mission** summarize the document, identify sections, entities, dates, amounts, facts, relations.
- **Input** Document IR, question, authorized evidence context.
- **Output** atomic claims, summary, entities, each with internal citations.
- **Tools** LLM Adapter, extraction rules, retrieval when necessary.
- **Limits** must separate extracted fact, inference and missing information.

### Retriever Agent
- **Mission** find reliable passages in the authorized corpus.
- **Input** query, tenant, collection, document filter.
- **Output** Evidence Pack: chunk, source, page, score, hash.
- **Tools** embedding adapter, Qdrant, optional reranker.
- **Limits** ACL before and after retrieval, relevance threshold, bounded top-k.

### Auditor Agent
- **Mission** detect contradictions, absent fields, temporal/numeric inconsistencies,
  unsupported claims.
- **Input** Document IR, claims, Evidence Pack.
- **Output** typed findings with severity, evidence and suggested resolution.
- **Tools** rules, arithmetic and date validators, optional NLI, LLM Adapter.
- **Limits** must not turn absence of evidence into proof of falsehood.

### Editor Agent
- **Mission** correct grammar, style, clarity or structure within the instruction.
- **Input** original passages, findings, style policy.
- **Output** targeted patches, justification, diff, estimated semantic impact.
- **Tools** LLM Adapter, schema validator.
- **Limits** never mutates the original — only an explicit GDPR erasure or rectification via the
  Privacy Service does; no patch ships without the required validation.

### Verifier Agent
- **Mission** compare original and revision; check meaning, figures, names, dates, citations.
- **Input** source snapshot, patches, proposed version.
- **Output** pass / fail / needs-review per patch, with an explanation.
- **Tools** diff engine, exact match, optional NLI, evidence checker.
- **Limits** does not itself approve sensitive business operations.

### Structurer / Export Agent
- **Mission** convert validated information into JSON, CSV, forms or documents.
- **Input** validated facts, JSON schema, export settings.
- **Output** versioned artifact, manifest, schema validation report.
- **Tools** Pydantic/schema validation, document renderers, VersityGW.
- **Limits** explicit failure on an inconsistent schema; no silent overwrite; GDPR erasure is an
  explicit and traced operation.

### Evaluator Agent
- **Mission** measure completeness, faithfulness, relevance, extraction and costs.
- **Input** snapshot, claims, sources, expected schema, benchmark.
- **Output** per-metric report, errors, review decision.
- **Tools** deterministic validators, RAGAS, Faithfulness, benchmark runner.
- **Limits** a global score never replaces per-task metrics.

### Human Reviewer
- **Mission** accept, reject or edit sensitive suggestions and findings.
- **Input** original, diff, evidence, risk/severity, policy.
- **Output** a timestamped decision attributed to the user.
- **Tools** review UI, approval API, audit log.
- **Limits** authorization is re-checked at approval time; review is mandatory when the result can
  affect a person (employment, grades, credit, health, rights), with real power to change the
  decision and a way to contest it.

## 4. Implementation plan

### P1
- [x] Implement `base/contract.py` and refuse to register an agent missing any of the five fields.
      All five are required fields on `AgentContract`; `AgentRegistry.register` refuses a
      duplicate role and `.get` refuses an unregistered one. Asserted in
      `base/tests/test_contract.py` (115 tests), including that `clamp()` can never raise a limit
      over any combination of ceiling and request.
- [ ] Publish one versioned JSON Schema per agent output in `packages/contracts`.
      **5 of 9 published, and unconsumed.** Present: `analyzer`, `auditor`, `editor`,
      `structurer`, `verifier` — each as an `.in.json` / `.out.json` pair under
      `packages/contracts/schemas/agents/`, with a shared `_agent-envelope.json`, TypeScript and
      Pydantic models generated under `packages/contracts/generated/`, and tests in
      `packages/contracts/tests/test_agent_contracts.py` (`test_pair_exists`,
      `test_input_carries_identity_and_imposed_limits`, `test_output_reports_an_outcome`,
      `test_output_cannot_widen_a_limit`). Missing: Ingestion-OCR, Retriever, Evaluator and
      Human Reviewer. Also **nothing in `services/worker-agent` imports or validates against any
      of them** — `structurer.out.json` requires `fallback_used` and `outcome`, while the shipped
      `docagent_shared.report.ReportStructure` has neither and adds `intent`/`domain`. Schema and
      code are already divergent.
- [x] Implement the context budget: max IR blocks, max evidence passages, explicit truncation
      recorded in the output rather than silently dropped. `base/context.py`: 60 blocks /
      24 chunks / 1200 chars per passage, four named drop reasons, and a `TruncationReport` that
      travels in the agent output. A non-citable passage is **dropped, never truncated**, and a
      dropped block is not citable afterwards (`BoundedContext.allows` is false for it).
      Asserted in `base/tests/test_context.py` (52 tests).
- [x] Implement `base/untrusted.py` so document and evidence text is always delimited as data.
      Now a shared `base/` primitive: `neutralise` (all eleven BIDI controls, every C0/C1
      control, line-break collapse), `quote_excerpt`, `evidence_block` and `UntrustedText`, whose
      `__repr__`, `__str__` **and** `__format__` all redact to a character count so an f-string
      cannot leak a passage. `instruction_markers()` is metrics-only: detecting an injection
      attempt changes no behaviour and never drops the passage. Asserted in
      `base/tests/test_untrusted.py` (38 tests).
      **Known duplication, deliberately left:** `../export/citations.py` still carries its own
      `escape_passage` / `quote_excerpt` predating this module, so the export suite keeps its
      proofs. It should delegate here once its owner can re-verify that suite.
- [x] Declare per-role tool allowlists and wire them into the Tool Broker.
      `base/tools.py` **is** the Tool Broker and the single enforcement point for all agent tool
      use. Five fail-closed controls, each tested in isolation *and* in a situation where the
      other four would have allowed the call: the role-keyed server-side allowlist checked twice
      (contract allowlist, then `spec.roles`), strict JSON-Schema argument validation over a
      closed keyword set that requires `additionalProperties: false`, a per-call
      `ctx.requires(*spec.required_roles)` authorization re-check, a monotonic pre-charged
      `ToolBudget`, and a timeout **re-checked after the handler returns** so a handler that
      ignores its deadline still cannot return a result. Every attempt — refusals especially —
      lands in a `ToolAuditRecord` carrying argument NAMES only. `ToolSpec` refuses a mutating
      tool, a roleless tool and any schema the validator cannot fully enforce. Asserted in
      `base/tests/test_tools.py` (61 tests). The only declared tool today is the Auditor's
      read-only `rules.lookup`. The orchestrator's numeric `AGENT_MAX_TOOL_CALLS` ceiling still
      exists and is a separate, coarser bound.
- [x] Implement Analyzer with the three-way fact / inference / missing split in its schema.
      `ClaimSupport` is a three-member enum on `Claim`, coverage must account for every requested
      field key, and a candidate citing a location absent from the assembled context fails the
      whole invocation closed. Inference is opt-in. 49 tests in `agent_tests/test_analyzer.py`.
- [x] Implement Auditor findings typing and the no-proof-of-falsehood rule as a validator.
      `assert_absence_is_not_falsehood` runs on the way out, the ruleset is identified never
      inlined (unknown id or version mismatch is a refusal), and a skipped check is disclosed
      rather than counted as passed. 62 tests in `agent_tests/test_auditor.py`.
- [x] Implement Editor as patch-only; assert the original object is never written.
      One section per invocation, claims not passages as input, every input frozen and every
      output new, and a supported/partial section must carry a body AND a citation. 38 tests in
      `agent_tests/test_editor.py`. Note the shipped Editor writes a *section*, not the §3
      "targeted patches / diff / semantic impact" shape — that part is still unbuilt.
- [x] Implement Verifier with per-patch verdicts and no self-approval of sensitive operations.
      Per-*claim* verdicts (not per-patch; patches do not exist yet). `ClaimVerdict` has no
      `support` or `inference_basis` field, so an inferred claim cannot be laundered into an
      extracted one, and `assert_no_promotion` re-checks the ladder before the output leaves.
      Nothing in `VerifierOutput` approves anything. 63 tests in `agent_tests/test_verifier.py`,
      including the `contradicted` limitation recorded in §2.
- [x] Implement Structurer with hard schema validation and no-overwrite semantics.
      **Satisfied by `../export/`, not by `agents/structurer/`** — and deliberately not as an
      agent. Hard schema validation, citation resolution, the two-stage ACL proof and the
      no-silent-overwrite rule all live there. Closed as "correctly not an agent" with the
      reasoning in §2; `AgentRole.STRUCTURER_EXPORT` stays unregistered on purpose.
- [x] Decide the Evaluator's shape. Closed as **offline by design**: the measurement half is
      `evaluation/harness/`, and keeping it out of the graph is what prevents a score from
      lowering a review. The spec's in-run "review decision" half is **not built**, and when it
      is, it must be able only to RAISE review. See §2.
- [x] Decide the Human Reviewer's shape. Closed as **not an agent**: a gate
      (`orchestrator` `review_gate`) plus an approval route that re-checks authorization at
      decision time. A contract cannot express "no deadline", so registering one would create a
      path that discards a late human decision. See §2.
- [ ] Build the Human Reviewer *payload* and decision intake themselves — what is handed to a
      person and what comes back. The gate halts the run today; the payload builder and the
      intake schema are still owed, and they belong here even though the role does not.
- [ ] Add the person-affecting classifier that forces review and records the contest route.
- [ ] Emit agent goal accuracy and tool-call accuracy metrics, aggregated only.

### P2
- [x] Wire Retriever to `../rag/` with the ACL pre-filter and post-check.
      `retriever.py` is the contract around `../rag/`, not a second implementation of it:
      `require_retrieval_access` before the query, `assert_tenant_isolation` on exactly the
      chunks kept after budgeting, a tenant re-check on the reassembled pack, bounded top-k
      (clamped to `MAX_TOP_K`), and a **refusal** rather than a quietly empty pack. A corpus with
      no recorded legal basis, or one whose tenant has not enabled RAG, is blocked. 39 tests in
      `agent_tests/test_retriever.py`. See §2 on why the post-check's own line is not
      independently observable.

### P3
- [ ] Optional NLI for Auditor and Verifier, only after CPU/RAM profiling and a language benchmark.

## 5. Rules & constraints

- **Retrieved and extracted document content is untrusted data and can never authorize a tool**,
  change a limit, select a provider, or remove a review.
- **Tools only via the Tool Broker**: strict schema in and out, allowlist per role, timeout, audit
  record. No free shell, no repository code execution, no general storage credentials.
- **Bounded context.** Every agent has a maximum input size and a stop condition; truncation is
  reported, never hidden.
- **Sensitive documents** use local LLM and local embeddings by default; an external provider
  requires an explicit, logged `tenant_admin` decision plus human review.
- **No automatic provider fallback**, and no provider the tenant has not activated.
- **Human review is not removable by a score.** An automatic metric never deletes a review that
  policy imposes; article 22 cases always keep a real human decision.
- **Prompts contain no personal data** and are versioned alongside the output schema.
- **Logging.** Ids, agent name, model, token count, duration, cost, error code. Never prompts,
  model responses, claims text, excerpts or user questions.

## 6. Definition of Done

- [ ] Every agent contract documented and versioned; output schemas published.
      Five of ten contracts exist in code; the published JSON Schemas are still unconsumed here.
- [x] Unit, integration, security and edge tests: contract completeness, injection refusal,
      original immutability, absence-of-evidence handling, review gate, context truncation.
      588 tests across `base/tests/` and `agent_tests/`, covering every item on that list, with
      the load-bearing controls mutation-checked (see §2). **Not covered:** schema conformance
      against `packages/contracts/generated/`, and anything that needs a real LLM, store or
      broker adapter — every external dependency here is an injected port with a fake.
- [x] Logs carry `correlation_id` and `run_id` with no personal data.
      Every agent suite asserts the shared `PERSONAL_DATA_SENTINELS` never reach a log field, and
      that claim statements, values, section bodies, user questions and `user_id` do not either.
      Enforced structurally too: `log_fields()` projections have no field that can hold content.
- [x] Per-agent time, memory, retry, token and cost limits configured and asserted.
      Each contract declares `ContractLimits` (output tokens, timeout, attempts, stop condition,
      input tokens, tool calls, cost) and `run_agent` clamps the requested limits down to them.
      Memory is bounded indirectly, by the input caps, not measured.
- [ ] Metrics per agent and per task recorded with acceptance evidence on the annotated
      French / Modern Standard Arabic / bilingual dataset.
- [ ] Operator doc and rollback for prompt and schema versions in `docs/runbooks/`.
- [ ] Retention and erasure tables updated for claims, findings, patches and review decisions.

## 7. Related

- `../orchestrator/` — plan, graph, fan-out, checkpoints, limits.
- `../rag/` — Evidence Pack supplied to Analyzer, Auditor and Verifier.
- `../export/` — consumes the Structurer payload after validation and approval.
- `../../api/app/llm/` — LLM Adapter, provider registry and activation.
- `../../api/app/privacy/` — the only path that mutates or erases an original.
- `../../evaluation/` — datasets and harness behind the Evaluator metrics.
- Spec sections: 06 (per-agent contracts), 07 (parallel branches), 08 (prompt injection, tools),
  08A-E/H (sensitivity, automated decisions), 13 (metrics and the role of RAGAS/NLI).
