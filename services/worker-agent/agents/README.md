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

Shipped today — **one** subpackage, and it is not one of the ten agents contracted in §3:

```
agents/
  structurer/              # report-structure selection -- see structurer/README.md
    subject.py  selector.py  adapt.py  templates/  lexicons/
    tests/                 # 596 tests, all passing
```

`agents/structurer/` answers "what shape should this report have?" from the user's subject and
*evidence statistics only*. It is **not** the "Structurer / Export Agent" of §3, which converts
validated facts into a schema-conformant artifact payload and does not exist. The naming
collision is a real trap — see the §4 note on that item.

There is no `base/`. A `find` across this unit for `contract.py`, `runtime.py`, `context.py`,
`untrusted.py`, `tools.py`, `prompts/` or `schemas/` returns nothing, so **none of the ten agent
contracts in §3 has an implementation**: the five fields under each heading below are
specification text, not enforced code. Of the agents named there, zero are built — no
Ingestion-OCR, Analyzer, Retriever, Auditor, Editor, Verifier, Structurer/Export, Evaluator or
Human Reviewer module exists.

Still specified, not built:

```
agents/
  base/
    contract.py            # agent contract template: mission, input, output, tools, limits
    runtime.py             # invoke, validate output, bounded retry, typed failure
    context.py             # context budget: max blocks, max evidence, truncation policy
    untrusted.py           # wraps document/evidence text as data, never instruction
    tools.py               # per-role allowlist declarations handed to the Tool Broker
  ingestion_ocr.py         # thin adapter over worker-ocr results, no extraction here
  analyzer.py              # summary, sections, entities, atomic claims
  retriever.py             # Evidence Pack request, ACL before and after
  auditor.py               # contradictions, gaps, temporal/numeric inconsistency
  editor.py                # targeted patches, never mutates the original
  verifier.py              # pass/fail/needs-review per patch
  structurer_export.py     # validated facts -> schema-conformant artifact payload
  evaluator.py             # per-metric report, review decision
  human_reviewer.py        # review payload build, decision intake, authorization re-check
  prompts/
    *.md                   # versioned prompt templates, no personal data
  schemas/
    *.json                 # output JSON Schemas, versioned with the agent
  tests/
    test_contracts.py      # every agent declares mission/input/output/tools/limits
    test_fact_inference.py # Analyzer separates fact / inference / missing
    test_auditor_absence.py# absence of evidence never becomes proof of falsehood
    test_editor_immutable.py # original is never modified
    test_injection.py      # document text asking for a tool is refused
    test_review_gate.py    # person-affecting result cannot ship without human review
```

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
- [ ] Implement `base/contract.py` and refuse to register an agent missing any of the five fields.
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
- [ ] Implement the context budget: max IR blocks, max evidence passages, explicit truncation
      recorded in the output rather than silently dropped.
- [ ] Implement `base/untrusted.py` so document and evidence text is always delimited as data.
      **The behaviour exists, in the wrong place and for one caller only:**
      `../export/citations.py` has `escape_passage()` (strips control characters and bidi
      overrides, collapses newlines) and `quote_excerpt()` (guillemet-delimited, deterministically
      truncated), proved by `test_escape_passage_keeps_injection_payloads_literal`,
      `test_escape_passage_drops_bidi_overrides_but_keeps_arabic_untouched` and
      `test_injected_generator_receives_inert_excerpts_and_must_cite_them`. It is export-local,
      not a shared `base/` primitive, so no future agent inherits it.
- [ ] Declare per-role tool allowlists and wire them into the Tool Broker.
      **Blocked: there is no Tool Broker.** A grep for `ToolBroker` / `tool_broker` and a `find`
      for a `broker/` directory across `services/` and `packages/` both return nothing. The only
      shipped bound on tool use is the numeric `AGENT_MAX_TOOL_CALLS` ceiling on store searches
      per run (`SupervisorState.tool_calls_used`) — a budget, with no schema check, no per-role
      allowlist, no timeout and no audit record. §5's "Tools only via the Tool Broker" is a rule
      awaiting an enforcement point.
- [ ] Implement Analyzer with the three-way fact / inference / missing split in its schema.
- [ ] Implement Auditor findings typing and the no-proof-of-falsehood rule as a validator.
- [ ] Implement Editor as patch-only; assert the original object is never written.
- [ ] Implement Verifier with per-patch verdicts and no self-approval of sensitive operations.
- [ ] Implement Structurer with hard schema validation and no-overwrite semantics.
      **Not satisfied by `structurer/`.** This item means the §3 Structurer / Export Agent
      (validated facts → artifact payload, no silent overwrite). The shipped
      `agents/structurer/` is a different actor: it picks a report *outline* and writes nothing.
      Do not tick this against it.
- [ ] Implement Evaluator reporting per metric and per task, with the global score last.
- [ ] Implement the Human Reviewer payload, decision intake and approval-time re-authorization.
- [ ] Add the person-affecting classifier that forces review and records the contest route.
- [ ] Emit agent goal accuracy and tool-call accuracy metrics, aggregated only.

### P2
- [ ] Wire Retriever to `../rag/` with the ACL pre-filter and post-check.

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
- [ ] Unit, integration, security and edge tests: contract completeness, injection refusal,
      original immutability, absence-of-evidence handling, review gate, context truncation.
- [ ] Logs carry `correlation_id` and `run_id` with no personal data.
- [ ] Per-agent time, memory, retry, token and cost limits configured and asserted.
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
