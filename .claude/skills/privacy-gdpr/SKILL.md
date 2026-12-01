---
name: privacy-gdpr
description: GDPR rules that gate DocAgent work — legal basis, sensitivity levels, retention, erasure across every store, subject rights, provider activation. Use before any change that stores, moves, or sends personal data.
---

# Privacy and GDPR

Read `services/api/app/privacy/README.md` and `docs/compliance/README.md`.

This is a requirements set, not a claim of compliance. Roles, legal bases and retention periods are
validated by the operator and each tenant. **GDPR work is P0, not a later phase.**

## Before a document is processed
A legal basis and a purpose exist for its type, or the corpus stays blocked in quarantine. The
uploader's consent does not cover the people named inside the document. Purposes are limited to
analysis, search, correction and export — never training, advertising, or reuse across tenants.

## Sensitivity levels
- **Standard** — no identified personal data. The tenant's activated provider.
- **Personal** — name, contact, contract, invoice, CV. Legal basis and retention mandatory,
  minimal excerpts only.
- **Sensitive** — health, religion, opinions, biometrics, offences, national ID, minors. Local LLM
  and local embeddings by default; an external provider only on an explicit, logged `tenant_admin`
  decision; human review required.

Chosen at upload. Unknown is treated as Sensitive.

## Retention (proposed, tenant-adjustable, never unlimited)
Documents and derived artefacts: tenant-defined, contract end + 30 days maximum · quarantine 7 d ·
exports 7 d with a 15-minute link · chunks and vectors: same as the document · LangGraph
checkpoints 7 d after the run · Redis 1 h · RabbitMQ and DLQ 7 d · logs and traces 30 d · audit
journal 12 months · accounts: usage + 30 d · backups 30 d rolling.

## Erasure
Verified request → access blocked → running jobs cancelled → erase per store → verify → report.
Every step is idempotent and re-runnable. PostgreSQL, VersityGW, Qdrant, Redis, RabbitMQ,
LangGraph state, worker temp files, logs, Tinyauth, backups, the provider, and already-exported
copies each have a named action.

Never report "erased" without proof. A failing store leaves the request open, access blocked, and
raises an alert. A legal retention obligation suspends erasure, with reason and date recorded.
The erasure register is kept separately and replayed against any restored backup.

## Rights
Access and portability · rectification (new version; the wrong value leaves the RAG index and
exports) · erasure · restriction and objection (document frozen: no LLM, no RAG, no export) ·
no automated decision with legal or significant effect without real human review, with explanation
and a way to contest. One month to respond, extendable by two when justified and announced.

## Always
- Any new store or column holding personal data joins the retention and erasure tables in the same
  change.
- No content, prompt, response, question, filename, or email in a log line.
- Decisions are attributed for audit and proof — never to rate or rank employees.
