# export — versioned artifact generation, manifest and short-lived signed links

> Deployment unit: worker-agent
> Spec sections: 02A (service 11), 06 (Structurer / Export), 07 (step 9), 08A-F/G/H, 12
> Phase: P1

## 1. Responsibility

The Export Service is the last gate of a run. It takes validated results, revalidates them
against the declared schema, renders PDF, DOCX, JSON or CSV, writes a versioned artifact plus a
manifest to VersityGW, and hands back a short-lived, user-bound, revocable signed link. It never
produces an artifact from unvalidated content and never produces one before a required approval
exists.

**Owns**
- Renderers for PDF, DOCX, JSON and CSV.
- Final schema validation before rendering, and explicit failure on an inconsistent schema.
- Export versioning and the no-silent-overwrite rule.
- The manifest: what was exported, from which document version, with which references.
- Signed-link issuance, expiry, user binding and revocation.
- Export history and audit rows.
- Article 19 notification of known recipients when an already-exported document is later erased.

**Does not own**
- Deciding that content is valid — `../agents/` (Verifier, Evaluator) and `../orchestrator/`.
- Approval permission checks — `../../api/app/policy/`.
- Erasure execution across storages — `../../api/app/privacy/`.
- Browser download UX — `../../../apps/web/`.

## 2. Structure

Shipped today: the cited in-memory report, the four renderers, the manifest, the `export.jobs`
consumer that joins them **and its runtime**: `entrypoint.py` (`docagent-export-worker`, the
`worker-export` compose service) wires the consumer to RabbitMQ (queue `export.render`) and
`adapters.py` implements its ports over the API's `/internal/v1/exports` routes. The worker
holds no database grant, no object-store credential and no egress: the API stores the bytes and
the manifest in `export_artifacts` (migration 0022) and serves the download, re-checking the ACL
per request. There is no signed link: a download is the BFF calling `GET /api/v1/exports/{id}`.

> **Note for anyone reading `docs/architecture/03-logical-services.md`:** that document has this
> folder exactly inverted. It claims the renderers do not exist. They do, and they are tested; what
> was missing was the consumer, which is what this change adds.

```
export/
  __init__.py              # the public surface: render_report, build_export_document,
                           # the four renderers, build_manifest
  report.py                # render_report(), SectionGeneratorPort, status/budget/ACL logic
  citations.py             # collect_citations, marker_for, escape_passage, quote_excerpt,
                           # assert_citation_invariant, assert_section_invariant
  errors.py                # export_forbidden, citation_unresolved, export_budget_exceeded,
                           # export_renderer_unavailable
  model.py                 # ExportDocument/Section/Citation, ExportLimits, ExportAclPort,
                           # build_export_document() — the ACL gate and every bound
  manifest.py              # ExportManifest, ValidationRecord, ReviewRecord, ArtifactRecord,
                           # artifact_key(), build_manifest(), manifest_bytes()
  renderers/
    common.py              # RenderedArtifact (+ sha256), assert_within_bytes,
                           # assert_document_cited
    json_export.py         # canonical JSON: sorted keys, no timestamp, byte-identical
    csv_export.py          # RFC 4180, QUOTE_ALL, formula-injection guard
    docx.py                # OOXML written with zipfile + stdlib; fixed ZIP timestamps
    pdf.py                 # render_pdf: WeasyPrint, refusing URL fetcher, page/byte bounds,
                           # engine_unavailable refusal (ADR 0022)
    pdf_html.py            # ExportDocument -> escaped HTML; ExportProof (review/validation)
    pdf_css.py             # the classique / moderne / rapport stylesheets, local only
    pdf_labels.py          # fr/ar/en section titles, status and proof labels, marker notes
    pdf_original.py        # theme `original`: source pages + per-page notes + classique appendix
  jobs.py                  # the export.jobs consumer: ExportJob, ExportJobWorker, renderer_for,
                           # ExportResultPort / ArtifactSinkPort / ExportLedgerPort /
                           # ExportSourcePort
  adapters.py              # the ports over /internal/v1/exports (claim, result, artifact,
                           # settle, source); report_from_api rebuilds the shared Report
  entrypoint.py            # docagent-export-worker: startup refusals (exit 78), heartbeat, consume
  tests/
    factories.py           # shared builders and the ACL / clock / logger doubles
    test_report.py         # 30 tests   test_citations.py   # 27 tests
    test_model.py          # 18 tests   test_json_export.py # 12 tests
    test_csv_export.py     # 16 tests   test_docx.py        # 15 tests
    test_pdf.py            # 20 tests   test_manifest.py    # 21 tests
    test_pdf_original.py   # 15 tests -- the original theme: notes, refusals, hostile uploads
    test_jobs.py           # 76 tests -- the consumer: the gates, the consume loop, themes and
                           #              Arabic PDF, idempotency, the artifact key version,
                           #              logs, the queue name the API publishes to
    test_adapters.py       # 30 tests -- the ports over httpx.MockTransport, entrypoint refusals
```

280 tests, all passing (`.venv/bin/python -m pytest services/worker-agent/export`, with the
`pdf` extra installed).

**PDF is WeasyPrint, in four themes** ([ADR 0022](../../../docs/adr/0022-weasyprint-for-designed-pdf-exports.md)).
The job's `settings.theme` (`queues/export.jobs.json`, absent = `classique`) picks the look:

| theme | look |
| --- | --- |
| `classique` | serif, black and grey, generous margins, numbered sections, page `n / N` |
| `moderne` | sans-serif, one teal accent, section cards, citation chips |
| `rapport` | cover page (title, run id, review date, locale, review proof), contents with page numbers, cited-source boxes, running header and footer |
| `original` | the uploaded PDF's own pages, one visible note on each cited page naming its blocks, then the report in `classique` |

Every designed theme prints translated section titles (fr / ar / en; an unknown key falls back to
the humanised section id, never the raw key), the body, every citation (document, version, page,
block), unsupported sections marked as such, the marker lines (`report.section.no_evidence`,
`…partial_evidence`, `…evidence_truncated`) as short notes, the review/validation proof
(`ExportProof`: review record id, decision, decision time, validation schema and verdict — never
the reviewer id) and a cited-sources table. Arabic renders right to left with embedded fonts; the
old "no PDF engine supports right-to-left" and cp1252 "not representable" refusals are gone.

Rules the PDF path keeps:

- **Document text is data.** Every value is HTML-escaped (`pdf_html.text`), the template names no
  URL, and the WeasyPrint URL fetcher refuses every URL, fatally. WeasyPrint/fontTools log records
  are discarded so a warning cannot quote a URL into stderr.
- **Fail closed.** WeasyPrint or its native libraries missing → `export_renderer_unavailable`,
  `reason=engine_unavailable`. `original` without a PDF source (image upload, encrypted,
  unreadable, over 6 MiB) → `export_renderer_unavailable` naming `classique`; a citation whose
  page the source does not have → `citation_unresolved`. Nothing falls back to another look.
- **Deterministic.** No `/CreationDate`, `/ModDate` or `/ID`; the date printed is the review's.
- **`original` notes pages, not blocks.** Citations carry no coordinates and the result route
  does not return the IR's boxes, so a highlight rectangle would be a guess.
- The source for `original` comes from `GET /internal/v1/exports/{id}/source`
  (`InternalExportSourceDocument`): the API serves it only to the lease holder, as the requester,
  ACL before and after, and **never for a Sensitive document** (`source_sensitive`); the worker
  re-verifies the sha256 header against the bytes and keeps them in memory only. A 409 is mapped by
  its `reason_code`: `source_*` → refused naming `classique`, `review_required` → forbidden,
  `export_not_leased` → requeued.
- **The upload is hostile parser input** (`pdf_original.py`, `pdf_sanitize.py`): its page count is
  checked against `max_pages - 1` before any page is copied (`source_too_many_pages`); every pypdf
  decompression is capped at 16 MB per stream (`source_decompression_limit`); links, widgets,
  attachments, multimedia, page/annotation actions, the catalog's open action, forms and names tree
  (JavaScript, embedded files) are stripped and unreferenced objects dropped; pypdf's logger and
  `warnings` are silenced because both interpolate values parsed from the file.

The extra is `pdf = ["weasyprint==70.0", "pypdf==7.1.1"]`; the image installs it plus Pango,
HarfBuzz, fontconfig, `fonts-dejavu-core` and `fonts-noto-core`
(`infra/docker/worker-agent.Dockerfile`). Locally: `uv pip install --python ../../.venv/bin/python`
the locked versions (see `uv.lock`); the PDF tests skip with a stated reason only when the native
libraries are absent. DOCX remains a second Arabic path.

Still specified, not built:

```
export/
  validation/              # final schema check against packages/contracts, typed failure
  versioning/              # history rows; the store-side overwrite refusal
  links/                   # signed URL issuance (15 min, user-bound), revocation, retention
  notifications/art19.py   # notify known recipients when an exported document is erased
```

`gate.py` is deliberately **not** a separate module. The gate is the order inside
`ExportJobWorker.execute()`, and putting it in its own file would make it a thing a caller could
forget to call. There is exactly one path from a delivery to an artifact, and every gate is on it.

## 3. Interfaces & contracts

**Inbound** — `export.jobs`, per `packages/contracts/queues/export.jobs.json`:
`{identity, result_ref, format, settings{include_citations, locale, redact_sensitive},
review_record_id, attempt}`. References only, and the `noContentFields` guard is re-enforced
consumer-side in `jobs.FORBIDDEN_FIELDS`: a delivery carrying a body or an excerpt is refused by
field *name* before pydantic sees the value, because a ValidationError message quotes its input.

```python
ExportJobWorker(results=ExportResultPort, acl=ExportAclPort, sink=ArtifactSinkPort,
                ledger=ExportLedgerPort, logger=..., clock=..., limits=None, max_attempts=3,
                poll_timeout_seconds=5.0)
    .handle_message(body: bytes, *, redelivered=False) -> ExportOutcome
    .run(consumer: ConsumerPort, *, max_messages: int | None = None) -> int
    .stop() -> None
```

**`run()` is new, and until it existed this was not a consumer.** There was `handle_message(body:
bytes)` and nothing that read a broker, so the module docstring called itself the `export.jobs`
consumer while no entry point could drive it. The classification is `AgentRunWorker.run`'s,
deliberately identical — requeue a transient failure, dead-letter a verdict or a contract breach,
ack a decided outcome — because the two queues have the same durability contract and two
different answers to "is this worth retrying" would be a bug waiting in whichever one was wrong.

`ConsumerPort` and `QueueMessage` are declared **in `jobs.py`**, not imported from
`orchestrator.ports`: `orchestrator.nodes.default_ports` imports `export.report`, so a
module-level import the other way would close a package cycle. They are the same three methods,
and `orchestrator.adapters.AmqpConsumer` satisfies both without knowing either exists — which is
what a structural Protocol is for, and this module already declares its own result, sink and
ledger ports rather than reaching across the unit.

**The order is the gate**, and every arrow refuses rather than degrades:

`assert_export_allowed(pre)` → `build_export_document` → `renderer_for` → `build_manifest` → sink

1. the caller may export every source version the result rests on — denied, frozen (art. 18/21)
   and *unanswered* all refuse; `build_export_document` asks again about what it actually
   assembled, so the ACL is checked before and after;
2. every claim resolves to a complete citation and the whole fits inside `ExportLimits`;
3. `build_manifest` cannot exist without a passing validation record and an **approving** review
   record — that is ADR 0013 on this path: no approval, no manifest, therefore no export;
4. the bytes leave **last**. Writing before the manifest exists would put an artifact in the store
   that no audit record describes.

`settings.include_citations=false` is refused by the contract itself, not just by the renderer: an
export without provenance is not a DocAgent export, and there is no flag to turn the product
invariant off.

**Idempotency** is `ExportLedgerPort.claim(export_id)`, where `export_id` is the export *job* id —
one accepted `POST /exports` is one export. A redelivery of a settled export is acknowledged, not
rendered again. A delivery that is about to be requeued is never written to the ledger, for the
reason `orchestrator/consumer.py` documents: a terminal row would make `claim()` refuse the retry
the attempt budget paid for.

- RabbitMQ `export.revoke` — from the Privacy Service on erasure, limitation or opposition.
- RabbitMQ `export.revoke` — from the Privacy Service on erasure, limitation or opposition.
- Internal read of validated results and the Structurer payload for the run.

**Outbound — what the consumer actually produces.** Measured, not asserted: all four formats
rendered through `ExportJobWorker` and the manifest printed. The download route the API still
owes (`GET /exports/{job_id}`) resolves against exactly these.

Object key, from `manifest.artifact_key()` — immutable and versioned:

```
exports/{tenant_id}/{run_id}/{export_id}/v{export_version}/export.{pdf|docx|json|csv}
exports/tenant-a/run-0001/job-0001/v1/export.json
```

`export_id` **is the export job id**: one accepted `POST /exports` is one export, and reusing the
run id would make a repeat export collide with the first. `export_version` is 1-based and
`artifact_key` refuses 0 — a repeat export is a **new version with its own manifest, never an
overwrite**. Every segment is an ADR 0019 opaque id; nothing parses anything out of one.

**That last guarantee was aspirational until 2026-12-03, and the gap was a deadlock.** Nothing
supplied `export_version`: `ExportJobWorker.execute` never passed one, so `build_manifest`'s own
`export_version: int = 1` default pinned **every artefact of every export at `v1`**. A sink
obeying the no-silent-overwrite rule then had to refuse the second export of an `export_id` — and
that refusal is `ExportSinkUnavailable`, a **retryable** code, so a legitimate re-export requeued
until its attempt budget dead-lettered it, logging what reads like a flaky object store. Measured
against a real broker and a real on-disk sink, not inferred.

`ExportJob` now carries `export_version` (1-based, `le=10_000`, default 1) and `execute` passes it
to `build_manifest`. The **producer owns the counter**: only the party that records exports knows
how many an `export_id` already has, and this worker holds no durable store to count them in —
raised as I4-5. It is deliberately not the same field as `attempt`: `attempt` is how many times
this delivery has been tried, `export_version` is how many distinct artefacts exist. Verified
live — `v1` and `v2` of one `export_id` coexist on disk, and replaying `v1` is refused with
nothing overwritten.

| format | `media_type` | `page_count` |
| --- | --- | --- |
| pdf | `application/pdf` | real (source pages + appendix for `original`) |
| docx | `application/vnd.openxmlformats-officedocument.wordprocessingml.document` | 0 — not paginated |
| json | `application/json` | 0 |
| csv | `text/csv; charset=utf-8` | 0 |

`manifest.json` sits beside the artifact as canonical sorted-key JSON. `manifest_of` is the
primary artifact's full key; `manifest_id` is a deterministic 32-char sha256 prefix over (tenant,
run, export, version, artifact hashes); `ArtifactRecord.content_hash` is `sha256:<64 hex>` of the
**exact** bytes stored, so a download is integrity-checkable. The manifest **carries no URL and no
token by design** — a link stored in a manifest is a credential stored in a manifest.

**A download must re-check the ACL; it may not inherit the export-time decision.** The consumer
checks `assert_export_allowed` three times while rendering, but a document can be frozen under an
art. 18/21 restriction, or erased, *after* the artifact is written. An artifact in the store is
not evidence that fetching it is still allowed — the same argument ADR 0013 makes for
approval-time authorisation. `assert_export_allowed(sources, ctx=, acl=, stage="download")` is
reusable as-is for that, and `manifest.sources` is already the right input shape.

**Two honest gaps.** `expires_at` exists on the manifest and nothing populates it; and
`artifact_key()` is called only for the artifact, so the manifest's own object key is not computed
anywhere (`MANIFEST_NAME` is the bare filename). A sink adapter should place it at the same
`v{n}/` prefix as `manifest_of` rather than inventing a second key shape.
- PostgreSQL: export rows, history, manifest pointer, link issuance and revocation audit.
- REST response to the API with the artifact ref and the signed link.

**Events**
- `export.events`: `export.validated`, `export.rendered`, `export.failed`, `link.issued`,
  `link.revoked`, `export.expired`. Ids, formats, sizes and codes only.

Manifest sketch (versioned in `packages/contracts`):

```
{ manifest_version, export_id, export_version, created_at,
  source: { document_id, version_id, source_hash },
  approval: { approval_ref, approved_by, approved_at },
  artifacts: [ { path, format, bytes, sha256 } ],
  citations: [ { page_number, block_id } ],
  schema_ref, recipients_known: [...] }
```

## 4. Implementation plan

### P2 — cited report rendering (shipped, library only)

This is the work that actually exists in this folder. It was unrecorded here until the
2026-12-03 audit; none of the P1 items below is satisfied by it.

- [x] `render_report()`: every planned section emitted, each either `SUPPORTED`, `PARTIAL` or
      `UNSUPPORTED`, never silently absent — `report.py:52`. Tests
      `test_every_planned_section_is_rendered_even_with_an_empty_pack`,
      `test_unsupported_required_section_is_still_emitted`,
      `test_partial_section_is_flagged_below_min_evidence`,
      `test_min_evidence_zero_still_needs_one_citation_to_be_supported`.
- [x] Citation set and markers: deduplicated, ordered by document/version/page/block, stable
      across input orders, markers one-based and matched to position — `citations.py:68,79,86`.
      Tests `test_collect_citations_deduplicates_identical_provenance`,
      `test_collect_citations_orders_by_document_version_page_block`,
      `test_collect_citations_is_stable_across_input_orders`,
      `test_body_markers_follow_citation_order_not_input_order`,
      `test_duplicate_provenance_is_cited_once_and_shares_its_marker`,
      `test_marker_for_refuses_an_uncited_passage`.
- [x] A cited section cannot exist without a citation, and an `UNSUPPORTED` one cannot carry one —
      `citations.py:119,163`. Tests `test_a_cited_status_without_citation_raises`,
      `test_unsupported_section_must_not_carry_citations`,
      `test_unsupported_section_must_state_a_body_key`,
      `test_every_citation_must_be_marked_in_the_body`,
      `test_a_cited_section_with_an_empty_body_raises`,
      `test_assert_section_invariant_rechecks_a_built_section`.
- [x] Passage text is inert: escaped, visibly quoted, control and bidi characters dropped, Arabic
      left intact — `citations.py:95,111`. Tests `test_escape_passage_keeps_injection_payloads_literal`,
      `test_escape_passage_drops_bidi_overrides_but_keeps_arabic_untouched`,
      `test_passage_text_renders_literally_and_changes_nothing`,
      `test_multiline_payload_cannot_forge_a_citation_line`,
      `test_arabic_excerpt_is_neither_reordered_nor_mirrored`.
- [x] ACL and tenant filter checked **before** any evidence is touched, and a foreign-tenant pack
      raises instead of being silently skipped — `report.py:228`. Tests
      `test_access_is_refused_before_any_evidence_is_touched`,
      `test_foreign_tenant_evidence_raises_instead_of_being_skipped`,
      `test_platform_admin_alone_cannot_render_tenant_content`, `test_content_roles_may_render`,
      `test_tenant_leak_error_details_carry_no_content`.
- [x] Per-section token budget with the cut declared in the body, never hidden —
      `report.py:167` and `BUDGET_TRUNCATED_BODY_KEY`. Test
      `test_budget_cut_reduces_citations_and_is_declared_in_the_body`.
- [x] An injected `SectionGeneratorPort` receives only inert excerpts and must cite them; a body
      without markers or an empty body is refused, and the generator is never called for an
      unsupported section — `report.py:39,190`. Tests
      `test_injected_generator_receives_inert_excerpts_and_must_cite_them`,
      `test_generator_body_without_citation_markers_is_refused`,
      `test_generator_returning_nothing_is_refused`,
      `test_generator_is_not_called_for_an_unsupported_section`.
- [x] Deterministic output; fixed strings are i18n keys, never prose; the `structurer.query.*` key
      is neither rendered nor logged. Tests `test_rendering_is_deterministic`,
      `test_fixed_strings_are_i18n_keys_and_titles_stay_in_the_spec`,
      `test_evidence_query_key_is_never_rendered_nor_logged`,
      `test_a_structure_without_recommendations_gains_no_section`.
- [x] Logs carry identifiers, statuses and counts only. Tests
      `test_logs_carry_identifiers_only_and_never_content`,
      `test_section_log_reports_status_and_counts_without_the_excerpt`.

### P1 — the Export Service

`[x]` done and tested · `[~]` partly done, with the remaining gap named · `[ ]` not started.

- [ ] Publish the manifest and export-request contracts in `packages/contracts`.
      **Half done:** `packages/contracts/schemas/export-manifest.json` and
      `packages/contracts/queues/export.jobs.json` exist, with generated models at
      `packages/contracts/generated/python/schemas/export_manifest.py` and
      `.../queues/export_jobs.py`. Nothing in this folder reads, validates against or is
      generated from either, so the contract and the code are unconnected.
- [x] **The gate is implemented**, as the order inside `ExportJobWorker.execute()` rather than a
      separate module a caller could forget to invoke (§2). An export job whose stored result has
      a failing validation record, or a review that is not `approve`, renders nothing and writes
      nothing: `build_manifest` refuses, and the sink is only reached after it returns. A job
      naming a `review_record_id` the stored result does not carry is refused outright rather than
      resolved in either direction. Tests `test_a_failed_validation_produces_no_artifact_in_the_store`,
      `test_a_non_approving_review_produces_no_artifact_in_the_store`,
      `test_a_job_naming_another_review_record_is_refused`,
      `test_nothing_is_written_to_the_store_before_the_manifest_exists`.
- [x] **The `export.jobs` consumer exists** (`jobs.py`, 682 lines, 55 tests). Contract refusal by
      field name, the three gates in order, the PDF theme dispatch (the Arabic-PDF refusal it
      once pinned was removed by ADR 0022: Arabic now renders),
      `export_id` idempotency, retryable-versus-terminal classification, and a log-leak sweep over
      a successful *and* a refused export. Still injected, still socket-free: `ExportResultPort`,
      `ArtifactSinkPort` and `ExportLedgerPort` have no adapter yet, so the consumer has never read
      a real delivery — the same honest caveat the orchestrator's consume loop carries.
- [ ] Implement final schema validation; on inconsistency, fail explicitly and emit no artifact.
- [x] Implement the shared intermediate export model and the four renderers on top of it.
      `model.py` adds `ExportDocument`/`ExportSection`/`ExportCitation` and
      `build_export_document()`, which checks the ACL **before** assembly and re-checks the
      assembled sources after (`model.py:assert_export_allowed`, stages `pre` and `post`), refuses
      a frozen document (`FROZEN_DOCUMENT_FORBIDDEN` includes `EXPORT_CREATE`), and refuses an
      unanswered ACL question. All four renderers exist and produce bytes:
      `renderers/json_export.py`, `renderers/csv_export.py`, `renderers/docx.py`,
      `renderers/pdf.py`. Every output is deterministic — no timestamp in any artifact, fixed ZIP
      entry times, no `/CreationDate` or `/ID` in the PDF. Tests
      `test_acl_is_checked_before_and_after_assembly`,
      `test_a_frozen_document_refuses_export_entirely`,
      `test_an_unanswered_acl_question_is_a_refusal_not_an_allowance`,
      `test_rendering_is_byte_identical_across_runs` (JSON, CSV, DOCX),
      `test_zip_entries_carry_a_fixed_timestamp_so_bytes_do_not_drift`,
      `test_rendering_is_stable_and_carries_no_clock` (PDF: same pages and text, no clock; not byte
      identity, which WeasyPrint does not keep across environments),
      `test_html_in_a_section_body_is_printed_as_text_and_fetches_nothing`,
      `test_markup_in_a_passage_cannot_become_xml`, `test_a_formula_leader_is_neutralised`,
      `test_an_uncited_section_is_refused_before_a_byte_is_written`.
- [~] Verify PDF and DOCX rendering for French, Modern Standard Arabic and bilingual content,
      including right-to-left paragraphs and tables. **DOCX done, PDF done (2026-12-08, ADR
      0022).** DOCX carries French, Arabic and bilingual content and marks RTL paragraphs — tests
      `test_arabic_text_is_carried_and_the_paragraph_is_marked_rtl`,
      `test_a_latin_document_is_not_marked_rtl`, `test_bilingual_content_keeps_both_scripts`.
      PDF renders French and Arabic in every theme — `test_each_theme_renders_a_readable_pdf_with_titles_citations_and_proof`,
      `test_arabic_renders_right_to_left_with_its_glyphs_embedded`,
      `test_arabic_inside_a_latin_locale_renders_instead_of_refusing`,
      `test_an_arabic_pdf_job_succeeds_in_every_designed_theme`. **Not done:** tables in either
      format (paragraph-only), and a visual check of Arabic shaping by a reader of Arabic.
- [~] Implement immutable object keys and the no-silent-overwrite rule: a repeat export becomes a
      new export version with its own manifest. **Key shape and manifest identity done:**
      `manifest.py:artifact_key()` builds
      `exports/<tenant>/<run>/<export_id>/v<n>/<artifact>` and refuses a version below 1, and
      `manifest_id` is a deterministic hash of (tenant, run, export, version, artifact hashes) so
      a repeat export cannot collide with the first. Tests
      `test_object_keys_are_immutable_and_versioned`,
      `test_a_repeat_export_version_gets_its_own_manifest_id`,
      `test_manifest_id_is_deterministic_for_the_same_bytes`, `test_a_zero_export_version_is_refused`.
      **Not done:** the store-side refusal — nothing writes to VersityGW yet, so no code checks
      that a key is absent before writing it.
- [x] Implement the manifest builder with artifact hashes and page/block citations.
      `manifest.py:build_manifest()` records the artifact list with `sha256:<hex>` of the exact
      produced bytes and byte size, the distinct source document versions and their hashes, every
      citation with page and block, the structure and template ids, the requesting identity and
      its roles, the correlation id, the disclosed `unsupported_section_ids`, and `exported_at`
      from the injected clock — the only timestamp in the whole export, which is what keeps the
      renderers deterministic. It refuses to build on a failed validation, a non-approving review,
      zero artifacts or a document whose citations were stripped. `manifest_bytes()` is canonical
      sorted-key JSON. Tests `test_manifest_records_what_was_exported`,
      `test_manifest_records_the_source_versions_and_their_hashes`,
      `test_manifest_records_every_citation_with_page_and_block`,
      `test_manifest_records_the_structure_and_template_ids`,
      `test_manifest_records_the_requesting_identity_and_its_roles`,
      `test_artifact_hash_matches_the_produced_bytes`, `test_a_failed_validation_produces_no_manifest`,
      `test_a_missing_approval_produces_no_manifest`,
      `test_a_document_whose_citations_were_stripped_is_refused`,
      `test_manifest_carries_no_url_and_no_token`,
      `test_manifest_bytes_are_canonical_and_deterministic`,
      `test_manifest_log_fields_carry_identifiers_and_counts_only`.
      **Contract delta to publish:** `packages/contracts/schemas/export-manifest.json` is
      `additionalProperties: false` and has no `structure_id`, `template_id`, `export_id`,
      `export_version`, `correlation_id`, `requested_by_id` or `artifacts[]` array, and its
      `run_id` requires a UUID. `ExportManifest` is a superset keyed to the contract's spellings
      (`source_hash`, `page_number`); the schema needs those fields added before the two can be
      validated against each other.
- [ ] Implement signed links: 15-minute expiry, bound to the requesting user, revocable.
- [ ] Implement the 7-day export-file retention job, with logging and failure alerting.
- [ ] Implement revocation triggers: erasure, limitation, opposition, permission loss.
- [ ] Record export history: who exported what, when, from which document version.
- [ ] Implement article 19 notification of known recipients when an already-exported document is
      later erased; record the notification in the erasure report.
- [ ] Add idempotency on `export_id` so a redelivered job cannot produce a duplicate artifact.
- [~] Export metrics: render duration, artifact size, failure codes, link issuance count.
      Artifact size, page count, content hash, section/citation counts and every failure code are
      emitted (`RenderedArtifact.log_fields`, `ExportManifest.log_fields`, the typed errors in
      `errors.py`). Render duration and link issuance are not, because neither a timer nor a link
      exists in this folder yet.

### P3
- [ ] Extract the export worker from `worker-agent` if render load justifies its own limits.
- [ ] Add a template registry for tenant-specific export layouts, versioned per tenant.

## 5. Rules & constraints

- **Export is gated.** It happens only after validation and after any required approval. The
  Exporter waits; it never decides that an approval was unnecessary.
- **Explicit failure on an inconsistent schema.** No partial artifact, no best-effort rendering,
  no silent field dropping.
- **No silent overwrite.** Object keys are immutable; a new export is a new version with a new
  manifest. GDPR erasure is the only deletion path, and it is explicit and traced.
- **Links are short-lived, user-bound and revocable**: file retained 7 days, link valid 15
  minutes, revoked immediately on erasure, limitation, opposition or permission loss.
- **ACL is checked before rendering and before link issuance**, and the tenant filter is applied
  to every read.
- **Article 19.** When an already-exported document is later erased, known recipients are
  notified and the notification is part of the erasure report.
- **Frozen documents** (limitation or opposition) cannot be exported at all.
- **Queues carry references.** Export jobs never carry document content.
- **Logging.** Ids, format, byte size, duration, error code. Never filenames chosen by users,
  never content, never the signed URL itself.
- **Isolation.** Runs non-root inside worker-agent, tmpfs scratch destroyed at job end, no
  outbound network beyond storage, queue and the internal API.

## 6. Definition of Done

- [~] Export request, manifest and link contracts documented and versioned. The **request**
      contract is now consumed and enforced (`jobs.ExportJob` against
      `packages/contracts/queues/export.jobs.json`). The manifest contract delta in §4 is still
      unpublished, and there is no link contract because there are no links.
- [~] Unit, integration, security and edge tests: **missing approval, inconsistent schema, repeat
      export (idempotency), RTL rendering and the cross-tenant result are covered** — 211 tests,
      55 of them on the consumer. Still missing, because the feature is: expired link, cross-user
      link use, revoked link, article 19 path.
- [x] Logs carry `correlation_id` and `run_id`, with no personal data and no signed URLs.
      `test_no_log_line_of_a_successful_export_carries_content`,
      `test_no_log_line_of_a_refused_export_carries_content`,
      `test_every_log_line_carries_the_correlation_id`, and `manifest_carries_no_url_and_no_token`.
- [~] Time, memory, retry and size budgets configured per render format and asserted.
      `ExportLimits` bounds sections, citations, body characters, bytes, pages and line width, and
      `max_attempts` bounds the retries. **Not done:** a wall-clock guard — `ExportLimits.timeout_ms`
      is declared and nothing enforces it, because the renderers are synchronous and bounded by
      the size limits instead. Named here rather than left to be discovered.
- [ ] Metrics (render duration, failure rate, link issuance and revocation counts) with
      acceptance evidence.
- [ ] Operator doc and rollback in `docs/runbooks/`; link-revocation procedure included.
- [ ] Retention and erasure tables updated for artifacts, manifests, history and links. **Not
      owed by this folder yet:** the consumer writes through `ArtifactSinkPort` and owns no store,
      so the row becomes due with the first real sink adapter, together with the object keys
      `manifest.artifact_key()` already produces.
- [ ] End-to-end erasure test: no artifact, manifest or usable link survives for the test
      document, and known recipients appear in the report.

## 7. Related

- `../agents/` — Structurer / Export Agent builds the payload validated here.
- `../orchestrator/` — step 9 of the run lifecycle triggers this folder.
- `../rag/` — supplies the page/block citations carried in the manifest.
- `../../api/app/policy/` — approval permission and ACL checks.
- `../../api/app/privacy/` — erasure, rectification, limitation; drives revocation and article 19.
- `../../../apps/web/` — download UX and export history screens.
- Spec sections: 02A (service 11), 06 (Structurer limits), 07 (step 9),
  08A-F (export retention 7 days / link 15 minutes), 08A-G (erasure, art. 19), 12 (REST contracts).
