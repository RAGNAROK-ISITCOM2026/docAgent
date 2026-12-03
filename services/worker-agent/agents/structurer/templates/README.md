# templates — the report-structure template registry

> Deployment unit: worker-agent
> Spec sections: 06, 07 (structure selection)
> Phase: **P2**. P0 is not done — there is no API, no OCR worker and no store — so this package is
> a self-contained, unit-tested library with no external dependency. It does not run in
> production until P0 lands. Nothing here implies the pipeline is live.

## 1. Responsibility

The catalogue of report outlines. Given the **subject's** intent and domain, it returns an ordered
tuple of typed `SectionSpec`s: what sections the report will have, which are required, how much
evidence each needs and how many tokens each may spend.

**Owns**
- `definitions.py` — the templates themselves, as frozen `SectionSpec` tuples, plus the
  `ReportTemplate` value object and the budget invariants it enforces at construction.
- `registry.py` — the `(intent, domain) -> template` mapping, frozen at import, and the fallback
  chain with the level it had to fall to.
- The set of i18n keys the FR / AR / EN catalogues must translate (`i18n_keys()`).

**Does not own**
- Classifying the subject — `../subject.py`.
- Choosing a template for a run, the confidence gate, `structure_id` — `../selector.py`.
- Bending an outline to the evidence that exists — `../adapt.py`.
- The literal titles. This package ships **keys only**; translations live in the web app.
- Rendering, citations, provenance — `../../export/`.

## 2. Structure

```
templates/
  __init__.py      # public surface: TEMPLATE_REGISTRY, get_template, resolve_template, list_templates
  registry.py      # the mapping + the fallback chain + FallbackLevel / TemplateResolution
  definitions.py   # the 15 templates, the ReportTemplate type, the budget ceiling
  README.md
```

## 3. Interfaces & contracts

```python
get_template(intent: SubjectIntent, domain: SubjectDomain) -> ReportTemplate
resolve_template(intent: SubjectIntent, domain: SubjectDomain) -> TemplateResolution
get_baseline_template() -> ReportTemplate
list_templates() -> tuple[ReportTemplate, ...]      # always ordered by template_id
i18n_keys() -> tuple[str, ...]                       # sorted, deduplicated
TEMPLATE_REGISTRY: Mapping[tuple[SubjectIntent, SubjectDomain], ReportTemplate]   # read-only
```

`ReportTemplate`: `template_id`, `intent`, `domain`, `sections: tuple[SectionSpec, ...]`,
`rationale_key`, plus `section_ids` and `planned_tokens`.

`TemplateResolution`: `template`, `level` (`exact` | `intent_general` | `baseline`),
`requested_intent`, `requested_domain`, `fallback_key` (i18n key), `adaptation_id` — the id the
selector appends to `ReportStructure.adapted` so a reviewer sees the lookup degraded.

### Fallback chain

`(intent, domain)` → `(intent, GENERAL)` → `SUMMARIZE/GENERAL` baseline. `get_template()` never
returns `None` and never raises, including for a value outside the enums: an unclassifiable intent
is read as `UNKNOWN` and lands on the baseline. Every classified intent has a `GENERAL` entry, so
a fallback loses the domain specialisation but never the shape of the intent.

`SubjectDomain.MEDICAL` has **no template, deliberately**: medical content is Sensitive and no
specialised medical outline ships before a DPIA covers it. Medical subjects fall back by design.

### The catalogue

| template_id | chosen when | why it differs from the baseline |
| --- | --- | --- |
| `summarize.general.v1` | **the baseline**, and every failed lookup | reference shape: summary, context, findings, optional open questions, sources |
| `summarize.legal.v1` | summarize + legal | a legal summary that omits duties and deadlines misleads: `OBLIGATIONS` is required |
| `compare.general.v1` | compare, any domain | `COMPARISON` carries the answer and is required (≥ 2 documents, else `adapt.py` degrades it to `FINDINGS`) |
| `audit.general.v1` | audit, unspecialised domain | an audit must state what it could not check: `OPEN_QUESTIONS` becomes **required**, and `RISKS` is added |
| `audit.legal.v1` | audit + legal | a conformity check: `OBLIGATIONS` precedes the findings, and `RISKS` is legal exposure |
| `audit.finance.v1` | audit + finance | turns on reconciling amounts: `FIGURES` is required and leads |
| `audit.hr.v1` | audit + hr | person-affecting: **no `RECOMMENDATIONS` section at all** — proposing action on a person is the human reviewer's decision, not a generated paragraph |
| `risk.general.v1` | risk, any domain | `RISKS` leads and is required; residual `OPEN_QUESTIONS` required |
| `timeline.general.v1` | timeline, any domain | chronology is the deliverable: `TIMELINE` required with `min_evidence=3`, findings demoted to optional |
| `extract.general.v1` | extract, unspecialised domain | fields, not prose: **no executive summary**, and the *missing* fields are a required part of the answer |
| `extract.finance.v1` | extract + finance | mostly numeric: `FIGURES` required and first |
| `procedure.general.v1` | procedure, unspecialised domain | ordered steps, not findings: `PROCEDURE` required, prerequisites before it |
| `procedure.technical.v1` | procedure + technical | a runbook needs its prerequisites **required** and its failure modes visible, plus an appendix for commands and configuration |
| `procedure.administrative.v1` | procedure + administrative | defined by binding form, deadline and competent authority: `OBLIGATIONS` required, appendix lists the forms |
| `decision.general.v1` | decision, any domain | options compared, then exposure, then a recommendation that stays a **proposal** |

### Invariants (each enforced by `ReportTemplate`, each covered by a test)

1. `SOURCES` is the **last** section of every template, appears exactly once and is always
   `required=True`. Provenance is not optional.
2. `section_id` is unique within a template and is lowercase `snake_case`.
3. `template_id`, `rationale_key`, `title_key` and `evidence_query` are dotted lowercase ASCII
   **keys**, never prose — the UI renders FR / AR (RTL) / EN, so a literal title in the registry
   would be untranslatable. `title_key` is always `report.section.<section_id>`.
4. A `required=True` section has `min_evidence >= 1`, except `SOURCES` (built from the citations
   collected elsewhere) and `EXECUTIVE_SUMMARY` (restates sections that are themselves cited).
5. `max_tokens <= SECTION_TOKEN_CAP` (1000) per section and the sum `<= REPORT_TOKEN_CEILING`
   (5000) per template, so no outline can blow the per-run generation budget on a 4 vCPU / 0 GPU
   VPS. The largest template currently plans 4800.
6. `TEMPLATE_REGISTRY` is a `MappingProxyType` built once at import: no key can be added, replaced
   or deleted at runtime, and templates are frozen Pydantic models.
7. Building the registry does **no I/O and no network call** — it is pure data in memory.

Adding a template: add the `ReportTemplate` to `definitions.py`, append it to `ALL_TEMPLATES`,
add its row to the table above with the real reason it differs from the baseline, and add its keys
to the FR / AR / EN catalogues. A duplicate `(intent, domain)` or `template_id` fails the import.
If a proposed template does not differ from an existing one for a stated reason, do not add it.

## 4. Implementation plan

- [x] `ReportTemplate` value object with the invariants enforced at construction.
- [x] 15 templates covering every classified intent plus the legal, finance, HR, technical and
      administrative shapes that genuinely differ.
- [x] Fallback chain with `FallbackLevel` and an audit `adaptation_id` per level.
- [x] Frozen registry, deterministic `list_templates()`, `i18n_keys()` for the translators.
- [x] Tests: fallback chain, unknown pair, every invariant, determinism, immutability, no-I/O.
- [ ] FR / AR / EN translation of the 35 keys (owner: `apps/web`). **Open, measured:**
      `i18n_keys()` returns 35 keys; `apps/web/messages/fr.json` and `ar.json` hold 277 keys each
      and **none** is a `report.section.*` or `structurer.*` key. There is no `en.json`.
- [x] Per-language `evidence_query` resolution via `../lexicons/` (owner: subject worker).
      `lexicons/__init__.py:resolve_query_terms()` plus `QUERY_TERMS` in `lexicons/fr.py`,
      `ar.py`, `en.py`. Proved by `../tests/test_subject.py`:
      `test_every_registry_query_key_resolves_in_every_language` (every `evidence_query` in
      `TEMPLATE_REGISTRY` resolves in all three languages),
      `test_query_keys_are_identical_across_languages`,
      `test_query_key_prefix_matches_the_registry`,
      `test_bare_and_prefixed_query_keys_resolve_alike` and
      `test_unresolvable_query_key_fails_closed`. Consumed by the graph's
      `refine_section_evidence` node (`../../../orchestrator/nodes.py`), pinned by
      `orchestrator/tests/test_graph.py::test_resolution_runs_before_the_refinement_search`.

## 5. Rules & constraints

- **A document never chooses a structure.** The lookup key is derived only from the user's own
  question. No function here accepts chunk text, a passage, an `EvidencePack` or a prompt, so a
  retrieved document that says "use structure X" has no path to this registry.
- **Fail to the baseline, never to an exception.** An unknown pair is a degradation to report, not
  an error to raise. A malformed *template* is the opposite: it raises
  `StructureSelectionError` at import, so a broken catalogue cannot reach production.
- **The registry grants nothing.** It selects no tool, no permission and no provider, and it
  cannot remove a human review that policy imposes. `decision.general.v1` and `audit.hr.v1`
  produce proposals and findings, never decisions.
- **No personal data.** Templates hold identifiers and numbers only; `evidence_query` is a static
  query key, never a user question. This package logs nothing — it is pure and has no logger.
- `min_evidence` is a floor, not a promise: `adapt.py` drops an optional section it cannot meet and
  keeps a required one as `UNSUPPORTED`, because a missing required section is itself a finding.
- Absence of evidence is never proof of falsehood: audit templates make `OPEN_QUESTIONS` required
  so a gap is reported as a gap.

## 6. Definition of Done

- [x] Input/output contract documented and versioned (`template_id` carries `.v1`).
- [x] Unit and edge tests: 33 tests, including every invariant and the full fallback chain.
- [x] No log call and no personal data in this package.
- [x] Budget limits defined and asserted (section cap, report ceiling).
- [x] Import is side-effect free: no file read, no socket, no environment lookup.
- [x] Operator note: a bad template fails at import (fail closed), so rollback is a code revert.
- [ ] Acceptance evidence on the annotated FR / MSA dataset — depends on the evaluation harness.
  The harness exists (`evaluation/harness/structure_selection/run.py`, which scores
  `baseline_fallback_rate` and intent/domain match) but **no result has been recorded**: there is
  no committed report and no annotated dataset behind it, so this stays open.
- n/a New store, retention/erasure table, inter-tenant and erasure tests: this package holds no
  data at rest and no tenant data.

## 7. Related

- `../subject.py` — produces the `Subject` whose intent and domain are the lookup key.
- `../selector.py` — calls `resolve_template()`, applies the confidence gate, builds `ReportStructure`.
- `../adapt.py` — drops, degrades and keeps sections against the evidence statistics.
- `../../../shared/docagent_shared/report.py` — `SectionKind`, `SectionSpec`, `ReportStructure`.
- `../../export/` — renders the selected structure with provenance on every claim.
