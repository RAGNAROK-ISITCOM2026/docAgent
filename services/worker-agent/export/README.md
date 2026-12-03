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

Shipped today: the cited in-memory report **and** the four renderers plus the manifest. What is
still absent is the *service* around them — no queue consumer, no storage write, no signed link.
Nothing here opens a socket, reads a database or installs a dependency.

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
    pdf.py                 # PdfEnginePort + LatinPdfEngine (real PDF 1.4, base-14 Helvetica)
                           # + EmbeddedFontPdfEngine (unimplemented, raises)
  tests/
    factories.py           # shared builders and the ACL / clock / logger doubles
    test_report.py         # 30 tests   test_citations.py   # 27 tests
    test_model.py          # 18 tests   test_json_export.py # 12 tests
    test_csv_export.py     # 16 tests   test_docx.py        # 15 tests
    test_pdf.py            # 17 tests   test_manifest.py    # 21 tests
```

156 tests, all passing (`.venv/bin/python -m pytest services/worker-agent/export -q`).

**PDF is deliberately split.** This unit declares `pydantic` and `docagent-shared` only — there
is no reportlab, fpdf or weasyprint available, and installing one is a VPS capacity decision, not
a renderer's. `LatinPdfEngine` is therefore written by hand and is complete for Latin script
(French accents included) via the base-14 Helvetica font with WinAnsiEncoding, so nothing is
embedded and the bytes are deterministic. Arabic needs font embedding, the bidi algorithm and an
Arabic shaper, none of which the standard library provides: `EmbeddedFontPdfEngine` is the named
adapter for that and **raises `export_renderer_unavailable`**. DOCX is the shipped Arabic path —
it is XML, so the text is carried verbatim and `<w:bidi/>`/`<w:rtl/>` let Word lay it out.

Still specified, not built:

```
export/
  jobs.py                  # RabbitMQ consumer for export.jobs, idempotent on export_id
  gate.py                  # refuses to render without validation + required approval
  validation/              # final schema check against packages/contracts, typed failure
  versioning/              # export_id allocation, history rows, overwrite refusal
  links/                   # signed URL issuance (15 min, user-bound), revocation, retention
  notifications/art19.py   # notify known recipients when an exported document is erased
```

## 3. Interfaces & contracts

**Inbound**
- RabbitMQ `export.jobs` — `{tenant_id, user_id, document_id, version_id, run_id, export_id,
  format, schema_ref, approval_ref, correlation_id}`. References only.
- RabbitMQ `export.revoke` — from the Privacy Service on erasure, limitation or opposition.
- Internal read of validated results and the Structurer payload for the run.

**Outbound**
- VersityGW write: `exports/<tenant_id>/<document_id>/<export_id>/<version>/<artifact>` plus
  `manifest.json`. Keys are immutable.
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
- [ ] Implement `gate.py`: an export job without a validation record and, where policy requires
      it, without an approval reference, fails with a typed error and renders nothing.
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
      `test_rendering_is_byte_identical_across_runs` (×4 formats),
      `test_zip_entries_carry_a_fixed_timestamp_so_bytes_do_not_drift`,
      `test_no_creation_date_or_file_id_is_embedded`,
      `test_an_injection_payload_stays_inside_one_pdf_string`,
      `test_markup_in_a_passage_cannot_become_xml`, `test_a_formula_leader_is_neutralised`,
      `test_an_uncited_section_is_refused_before_a_byte_is_written`.
- [~] Verify PDF and DOCX rendering for French, Modern Standard Arabic and bilingual content,
      including right-to-left paragraphs and tables. **DOCX done, PDF partial.** DOCX carries
      French, Arabic and bilingual content and marks RTL paragraphs — tests
      `test_arabic_text_is_carried_and_the_paragraph_is_marked_rtl`,
      `test_a_latin_document_is_not_marked_rtl`, `test_bilingual_content_keeps_both_scripts`.
      PDF is verified for French (`test_french_accents_survive_the_winansi_encoding`) and refuses
      Arabic explicitly rather than mangling it
      (`test_arabic_refuses_explicitly_and_names_the_missing_capability`,
      `test_arabic_in_a_latin_locale_still_refuses_rather_than_mangling_the_text`). **Not done:**
      an RTL-capable PDF engine (needs an embeddable font + bidi + shaping, i.e. a new
      dependency) and tables in either format — both are still paragraph-only.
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

- [ ] Export request, manifest and link contracts documented and versioned.
- [ ] Unit, integration, security and edge tests: missing approval, inconsistent schema, repeat
      export, expired link, cross-user link use, revoked link, RTL rendering, article 19 path.
- [ ] Logs carry `correlation_id` and `run_id`, with no personal data and no signed URLs.
- [ ] Time, memory, retry and size budgets configured per render format and asserted.
- [ ] Metrics (render duration, failure rate, link issuance and revocation counts) with
      acceptance evidence.
- [ ] Operator doc and rollback in `docs/runbooks/`; link-revocation procedure included.
- [ ] Retention and erasure tables updated for artifacts, manifests, history and links.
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
