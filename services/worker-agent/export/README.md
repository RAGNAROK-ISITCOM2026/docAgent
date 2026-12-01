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

## 2. Planned structure

```
export/
  jobs.py                  # RabbitMQ consumer for export.jobs, idempotent on export_id
  gate.py                  # refuses to render without validation + required approval
  validation/
    schema_check.py        # final validation of the payload against the declared schema
    consistency.py         # cross-field and reference checks, explicit typed failure
  renderers/
    pdf.py                 # deterministic PDF rendering, embedded fonts, RTL support
    docx.py                # DOCX rendering from the same intermediate model
    json_export.py         # schema-conformant JSON
    csv_export.py          # flattening rules, declared delimiter and encoding
    model.py               # single intermediate export model shared by all renderers
  versioning/
    naming.py              # export_id, version number, immutable object key
    history.py             # export history rows: who, when, what, which version
    overwrite.py           # refuses to replace an existing key; always a new version
  manifest/
    builder.py             # artifact list, hashes, source document/version, citations
    schema.py              # manifest contract, versioned
  links/
    signer.py              # signed URL issuance: 15 minutes, bound to the user
    revocation.py          # revoke on demand, on erasure, on permission loss
    retention.py           # delete the export file after 7 days
  notifications/
    art19.py               # notify known recipients when an exported document is erased
  tests/
    test_gate.py           # no approval => no export
    test_schema_failure.py # inconsistent schema fails explicitly, no partial artifact
    test_no_overwrite.py   # a second export creates a version, never replaces
    test_link_expiry.py    # link dead after 15 minutes, file gone after 7 days
    test_user_binding.py   # another user's token cannot use the link
    test_art19.py          # erasure of an exported document notifies known recipients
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

### P1
- [ ] Publish the manifest and export-request contracts in `packages/contracts`.
- [ ] Implement `gate.py`: an export job without a validation record and, where policy requires
      it, without an approval reference, fails with a typed error and renders nothing.
- [ ] Implement final schema validation; on inconsistency, fail explicitly and emit no artifact.
- [ ] Implement the shared intermediate export model and the four renderers on top of it.
- [ ] Verify PDF and DOCX rendering for French, Modern Standard Arabic and bilingual content,
      including right-to-left paragraphs and tables.
- [ ] Implement immutable object keys and the no-silent-overwrite rule: a repeat export becomes a
      new export version with its own manifest.
- [ ] Implement the manifest builder with artifact hashes and page/block citations.
- [ ] Implement signed links: 15-minute expiry, bound to the requesting user, revocable.
- [ ] Implement the 7-day export-file retention job, with logging and failure alerting.
- [ ] Implement revocation triggers: erasure, limitation, opposition, permission loss.
- [ ] Record export history: who exported what, when, from which document version.
- [ ] Implement article 19 notification of known recipients when an already-exported document is
      later erased; record the notification in the erasure report.
- [ ] Add idempotency on `export_id` so a redelivered job cannot produce a duplicate artifact.
- [ ] Export metrics: render duration, artifact size, failure codes, link issuance count.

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
