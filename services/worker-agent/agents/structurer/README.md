# structurer — subject-driven report structure selection

> Deployment unit: worker-agent
> Spec sections: 06 (agent contracts), 08 (prompt injection), 13 (metrics)
> Phase: P2 — library only, not live (see §5)

## 1. Responsibility

This package answers one question: **given the user's subject and the evidence that actually
exists, what is the shape of the report?** It produces a `ReportStructure` — an ordered outline of
typed `SectionSpec`s — and nothing else. It renders nothing, retrieves nothing, calls no provider.

**Owns**
- `selector.py` — `select_structure()`: template lookup with a fallback chain, the confidence
  gate, evidence adaptation, and the deterministic `structure_id`.
- `adapt.py` — `adapt_to_evidence()`: the drop / degrade / keep rules, and the audit ids that
  explain every difference between the template and the emitted outline.
- `subject.py` — `analyse_subject()`: rule-based intent/domain classification (no LLM call).
- `templates/` — `TEMPLATE_REGISTRY`, `get_template()`: the per-(intent, domain) outlines.

**Does not own**
- Retrieval, reranking, budget, `EvidenceProfile` construction — `../../rag/`.
- Section rendering, citation collection, provenance on claims — `../../export/`.
- Workflow choice, plan validation, review requirements — `../../orchestrator/`.
- ACL, roles, quotas — `../../../api/app/policy/`. A structure grants no right.

## 2. Structure

Everything below exists and is tested: **596 tests across the four test files**, all passing.

```
structurer/
  __init__.py              # re-exports analyse_subject, get_template, select_structure,
                           # adapt_to_evidence
  subject.py               # worker E: text -> Subject (intent, domain, entities, confidence)
  lexicons/                # worker E: fr / ar / en cue tables
  templates/               # worker F: TEMPLATE_REGISTRY, get_template(intent, domain)
  selector.py              # select_structure(), compute_structure_id()
  adapt.py                 # adapt_to_evidence(), the thresholds, the audit ids
  tests/
    test_selector.py       # 433: intent/domain paths, fallback chain, confidence gate,
                           # structure_id stability, injection inertness, log hygiene
    test_adapt.py          # 25: every degradation rule and its boundary, order preservation
    test_subject.py        # 105: per-language intent/domain, Arabic folding, entities,
                           # lexicon table integrity, query-key resolution, log hygiene
    test_templates.py      # 33: registry invariants, fallback chain, determinism, no-I/O
```

## 3. Interfaces & contracts

```python
select_structure(subject: Subject, *, available: EvidenceProfile,
                 logger: LoggerPort) -> ReportStructure

adapt_to_evidence(sections: Sequence[SectionSpec],
                  profile: EvidenceProfile) -> tuple[tuple[SectionSpec, ...], tuple[str, ...]]

compute_structure_id(template_id: str, section_ids: Sequence[str],
                     adapted: Sequence[str]) -> str
```

All types come from `docagent_shared` — `Subject`, `SectionSpec`, `SectionKind`,
`ReportStructure`, `EvidenceProfile`, `LoggerPort`, `StructureSelectionError`. This package
redefines none of them, and imports `EvidenceProfile` from its owner
(`docagent_shared.evidence`) rather than through `rag.evidence`, so `agents/` needs no dependency
on `rag/`. Worker D derives the value: `profile_evidence(pack) -> EvidenceProfile`.

`evidence_query` is a **static i18n key** shaped `structurer.query.*`, not a query. This package
passes it through byte-for-byte, including through a degradation. Resolve it to per-language text
**before** the index call — sending a key to the vector store means silent zero recall.

### The selection algorithm

1. **Guard the input.** `available` must be an `EvidenceProfile` and must expose no
   passage-bearing attribute. Anything else — an `EvidencePack`, a profile subclass carrying
   `chunks` — raises `StructureSelectionError`. Fail closed.
2. **Confidence gate.** `subject.confidence < 0.45` ⇒ `templates.get_baseline_template()`, with
   `adapted[0] == "low_confidence_baseline"` and `fallback_level == "low_confidence"`. An
   ambiguous subject never gets a guessed specialised structure, and the specialised lookup is
   not even consulted.
3. **Template lookup** (confident subjects only) via `templates.resolve_template()`, which owns
   the chain `(intent, domain)` → `(intent, GENERAL)` → `(SUMMARIZE, GENERAL)` baseline and
   reports how far it fell. Its `adaptation_id` — `template_fallback_intent_general` or
   `template_fallback_baseline` — is appended to `adapted`; an exact hit adds nothing. The
   registry is the single source of truth for the chain, so this module does not re-implement it.
   A template that is missing or sectionless raises `StructureSelectionError` — never `None`,
   never an empty outline.
4. **Evidence adaptation** — `adapt_to_evidence`, table below.
5. **`structure_id`** — see §3 "Determinism".
6. **Log** one `structurer.structure_selected` event, identifiers only.

`ReportStructure.intent` / `.domain` always echo the *subject*, even when the baseline was used:
the gate changes the outline, not the record of what was asked.

A degraded section keeps its `section_id` (so the audit id and `structure_id` stay traceable) and
takes the `title_key` of its new kind — `report.section.findings`, `report.section.context`. Those
keys already exist in the registry's i18n set, because templates define sections with those ids.

### Adaptation rules (as implemented)

| Section | Condition on the profile | Outcome | Audit id |
| --- | --- | --- | --- |
| any, `required=False` | `chunk_count < min_evidence` | **dropped** | `dropped_insufficient_evidence:<id>` |
| any, `required=True` | `chunk_count < min_evidence` | **kept**, renders `UNSUPPORTED` | `unsupported_insufficient_evidence:<id>` |
| `COMPARISON` | `distinct_documents < 2` | degraded to `FINDINGS` (same `section_id`, `title_key` follows the new kind) | `comparison_to_findings:<id>` |
| `TIMELINE` | `chunks_with_dates < 3` | degraded to `CONTEXT` | `timeline_to_context:<id>` |
| `FIGURES`, `required=False` | `numeric_dense_chunks < 1` | **dropped** | `figures_dropped:<id>` |
| `FIGURES`, `required=True` | `numeric_dense_chunks < 1` | **kept**, renders `UNSUPPORTED` | `figures_unsupported:<id>` |
| `SOURCES` | absent from the template | appended last, `required=True`, `min_evidence=0` | `sources_appended` |
| `SOURCES` | present but `required=False` | forced `required=True` | `sources_required:<id>` |
| `SOURCES` | present but not last | moved last | `sources_moved_last:<id>` |
| `SOURCES` | declared more than once | first kept, the rest dropped | `sources_duplicate_dropped:<id>` |

A required section is **never** dropped: its absence is itself a finding, and dropping it would
hide the gap from the reviewer. That invariant also wins over the `FIGURES` drop rule — the two
§6 bullets collide, and transparency wins. Degradation is a change of kind, not a drop, so it
applies to required and optional sections alike. Feasibility (`min_evidence`) is checked *after*
degradation, on the resulting section. `SOURCES` is exempt from the `min_evidence` check.

Adaptation only ever **drops** or **degrades**; it never adds a section. Only `SOURCES` may be
synthesised. The catalogue's deliberate gaps are therefore preserved, and two matter:
`audit.hr.v1` withholds `RECOMMENDATIONS` because recommending action about a person is the human
reviewer's call, and `SubjectDomain.MEDICAL` has no template at all (Sensitive data, no DPIA) so
it travels the ordinary fallback chain. **Nothing here special-cases a domain or hands a withheld
section back**; both invariants are asserted in `tests/test_selector.py`.

Order is preserved; dropping never reorders the remainder; `adapted` follows section order, so
the audit trail reads in outline order.

### Determinism

`structure_id = "st-" + sha256(payload)[:32]` where
`payload = template_id ␟ "␞".join(section_ids) ␟ "␞".join(adapted)`
(U+001F field separator, U+001E item separator — characters that cannot occur in an id, so
`("a","b")` can never collide with `("ab",)`).

`hashlib`, never `hash()`: the built-in is salted per interpreter and would make ids
unreproducible across runs and across workers. Golden digests are asserted in
`tests/test_selector.py`, plus a subprocess comparison under `PYTHONHASHSEED=random`.

## 4. Implementation plan

Tests run against the real registry, the real Pydantic models and the project venv:

```
.venv/bin/python -m pytest services/worker-agent/agents/structurer/tests/test_selector.py \
                           services/worker-agent/agents/structurer/tests/test_adapt.py -q
```

(458 passed — that command covers two of the four files. The whole package is 596; the whole
`services/worker-agent` unit is 1064 passed, 0 failed, re-verified 2026-12-03. The system
interpreter is 3.14 without pydantic or pytest; use the venv.)

### P2 (done in this change)
- [x] `adapt_to_evidence` with every rule in the table and its boundary tests.
- [x] `select_structure`: input guard, confidence gate, fallback chain, deterministic id.
- [x] `compute_structure_id` with collision-safe separators and golden digests.
- [x] Tests: all intent × domain paths, the gate at 0.44/0.45, each degradation at its exact
      boundary (1 vs 2 documents, 2 vs 3 dated chunks, 0 vs 1 numeric-dense chunk),
      required-vs-optional unmet behaviour, order preservation, cross-process id stability,
      injection inertness, log hygiene, `evidence_query` key pass-through, and the two
      catalogue gaps (`audit.hr.v1` without RECOMMENDATIONS, MEDICAL not special-cased).

### When P0 lands
- [ ] Wire `select_structure` behind the Retriever/Structurer agent contract in `../base/`.
      **`../base/` does not exist** — no `contract.py`, `runtime.py`, `context.py`, `untrusted.py`
      or `tools.py` anywhere in this unit. Nothing to wire into yet.
- [ ] Publish `ReportStructure` as a versioned JSON Schema in `packages/contracts`.
      **Published but divergent:** `packages/contracts/schemas/agents/structurer.out.json` exists
      with generated TS/Pydantic models and is covered by
      `packages/contracts/tests/test_agent_contracts.py::test_pair_exists[structurer]`. It is not
      this package's type: the schema requires `fallback_used` and `outcome`, which
      `docagent_shared.report.ReportStructure` lacks, and omits `intent`/`domain`, which it has.
      Neither side is generated from the other. Reconciling the two is the remaining work.
- [ ] Record the structure-selection step in the orchestrator run state and its checkpoints.
      **Run state yes, checkpoints no:** the `select_structure` node records a `NodeTrace` into
      `SupervisorState` (`../../orchestrator/nodes.py`, pinned by
      `orchestrator/tests/test_graph.py::test_graph_runs_end_to_end`). There is no checkpoint
      store — `orchestrator/README.md` §4 still owns that P1 item — so nothing is persisted.
- [ ] Emit metrics: fallback-level distribution, adaptation-id frequency, gate rate.
      **One of three, offline only:** `evaluation/harness/structure_selection/run.py` computes
      `baseline_fallback_rate` (the gate rate). It does not break down `exact` vs
      `intent_general` vs `baseline`, does not count adaptation ids, and no result has been
      recorded. Nothing is emitted at runtime — this package has no metrics port.

## 5. Rules & constraints

- **The subject must always originate from the user, never from document text.** `analyse_subject`
  is injection-*resistant*, not injection-proof: an injected intent word cannot make its intent
  win, but it can tie with the genuine cue, push `confidence` below `0.45`, and so force
  `UNKNOWN` and the baseline template (pinned by
  `test_injected_intent_word_can_dilute_but_never_dictate`). That is harmless while the subject is
  the user's own question — degrading to the baseline is safe. It stops being harmless the moment a
  subject is composed from retrieved content, for example a "suggested question" derived from a
  document: a crafted passage could then steer every report in a corpus to the baseline outline.
  Any feature that proposes a subject from document text must therefore classify the **user's
  accepted wording**, and must not feed passage text into `analyse_subject`.

- **The security property of this package.** Structure is a function of the subject and of
  *evidence statistics only*. That is why the parameter is `EvidenceProfile` (counts, distinct
  document ids, date presence, numeric density) and never `EvidencePack`. No code path here
  accepts or inspects chunk text; `tests/test_selector.py` asserts it both behaviourally and by
  AST inspection of the modules. **A retrieved document can never choose the report's shape**,
  whatever a passage claims to instruct.
- **Never log the subject.** `subject.text` and `subject.entities` are the user's question and
  are personal data. The one log event carries `structure_id`, `template_id`, `fallback_level`,
  `intent`, `domain`, `confidence`, the `adapted` ids and `section_count`. `run_id` and
  `correlation_id` come from the injected request-scoped `LoggerPort`: the contract signature
  carries no `RequestContext`, so this package cannot and does not invent them.
- **Fail closed.** No baseline template ⇒ `StructureSelectionError`. Non-profile input ⇒
  `StructureSelectionError`. Never a `None`, never a silent empty outline.
- **A structure grants nothing.** It selects no tool, no provider and no permission, and it can
  never remove a human review that policy imposes. Section *kinds*, not rights.
- **Pure and deterministic.** No I/O, no clock, no global state, no network at import time. Same
  subject + same profile ⇒ byte-identical structure. Inputs are never mutated: degradation
  returns a copy.
- **Phase.** This is **P2** work. Project rules say P2 does not start before P0 is measurably
  done, and P0 is not done: there is no API, no OCR worker and no store. The user asked for this
  feature explicitly, so it is built now as a self-contained, unit-tested **library** with every
  external dependency behind a port. **It does not run in production until P0 lands**, and
  nothing here implies the pipeline is live.

## 6. Definition of Done

- [x] Input/output contract documented (§3) and versioned with the shared types.
- [x] Unit, security and edge-case tests: every intent/domain path, the confidence gate, each
      degradation boundary, required-vs-optional unmet, cross-process `structure_id` stability,
      `EvidencePack` rejection, injection inertness.
- [x] The single log event carries no personal data; a test asserts the subject text and
      entities never appear in it.
- [ ] Time/memory limits: not applicable — pure CPU, no allocation beyond the outline; the
      enclosing node budget lives in `../../orchestrator/supervisor/limits.py`.
- [ ] Metrics and acceptance evidence: pending P0, no runtime to measure.
- [ ] Operator doc and rollback: pending P0; a template or threshold change is a code change,
      reverted by revert.
- [x] No new store, no new column, no personal data at rest ⇒ retention and erasure tables
      unchanged.
- [x] No tenant data path ⇒ no inter-tenant surface in this package; isolation is enforced in
      `../../rag/` before a profile is ever built.

## 7. Related

- `../../rag/evidence.py` — `profile_evidence(pack) -> EvidenceProfile`, the only input besides
  the subject.
- `../../export/report.py` — consumes `ReportStructure` and renders unmet sections as
  `UNSUPPORTED`.
- `../../orchestrator/` — places structure selection in the plan; the Decision Maker chooses the
  workflow, this package chooses the outline.
- `../../../shared/docagent_shared/` — `Subject`, `SectionSpec`, `ReportStructure`, ports, errors.
- `../README.md` — the agent contract template this step is wired into at P1/P2 integration.
