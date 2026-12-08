# 08 - Data sensitivity policy and its consequence for provider choice

> Deployment unit: api, worker-ocr, worker-agent
> Spec sections: 08A-D, 08A-E
> Phase: P0

**Status: requirements to implement. This document is not a claim of compliance.** The mapping of a
tenant's document types onto sensitivity levels is a tenant decision; the art. 9 and art. 10
conditions are legal judgements. **[NEEDS-SIGNOFF per tenant]** for the mapping,
**[NEEDS-SIGNOFF]** for the art. 9/10 conditions and the national-law additions.

## 1. The rule in one line

**Unknown sensitivity is treated as Sensitive, and Sensitive uses local inference and local
embeddings by default.** An external provider may receive Sensitive content only on an explicit,
logged `tenant_admin` decision, and only where a human review stands between the result and any
consequence for a person.

## 2. Levels

The compliance vocabulary is three levels — **Standard**, **Personal**, **Sensitive**. The code
uses four: `public`, `internal`, `confidential`, `sensitive`
(`services/shared/docagent_shared/evidence.py:17`). The two must be read together, so the mapping is
stated here rather than left to be guessed:

| Policy level | Code value(s) | What it means | Examples (synthetic) |
|---|---|---|---|
| Standard | `public`, `internal` | no personal data, or personal data of a purely organisational kind | a published price list; an internal process description |
| Personal | `confidential` | ordinary personal data | a supplier contact sheet; an invoice naming a buyer |
| Sensitive | `sensitive` | art. 9 special categories, art. 10 criminal-offence data, or anything whose disclosure would seriously harm a person | a medical certificate; a disciplinary file; a legal brief |

`Sensitivity.resolve()` (`evidence.py:33`) returns `SENSITIVE` for a missing, unknown or
unparseable value, and `Sensitivity.most_restrictive()` returns `SENSITIVE`. The fail-closed default
is therefore implemented in the shared library, not merely specified.

**[NEEDS-SIGNOFF]** — the four-to-three mapping above should be confirmed, or the vocabulary
unified in one direction. Two vocabularies for one concept is a drift risk.

## 3. Art. 9 and art. 10

Art. 9 special categories: racial or ethnic origin, political opinions, religious or philosophical
beliefs, trade-union membership, genetic data, biometric data processed to identify a person, data
concerning health, and data concerning sex life or sexual orientation.

Processing is prohibited unless an art. 9(2) condition applies — explicit consent; employment and
social security law; vital interests; a not-for-profit body's members; data made public by the
subject; legal claims; substantial public interest; health or social care; public health; archiving,
research or statistics. Several of those require a basis **in Union or Member State law**, which is
where national law enters — [`15-national-law.md`](15-national-law.md).

Art. 10 criminal-offence data requires official authority or an authorisation under Union or Member
State law with appropriate safeguards.

A corpus containing art. 9 or art. 10 data without a recorded condition is **blocked**. The
condition is recorded against the document type in
[`04-legal-basis-register.md`](04-legal-basis-register.md).

| Document type | Art. 9 category present | Art. 9(2) condition | National-law instrument | Recorded by / date |
|---|---|---|---|---|
| `<to be completed>` | `<...>` | `<...>` | `<...>` | `<name / date>` |

**[NEEDS-SIGNOFF per tenant]**

## 4. Declaration at upload, and what happens when it is wrong

The sensitivity level is a **mandatory input at upload**, alongside the legal-basis reference
(`services/api/app/documents/schemas.py:76` states both are mandatory inputs). A declaration that is
absent or unparseable resolves to Sensitive rather than being rejected, so the fail-closed path is
the quiet path.

Two failure modes to plan for:

- **Under-declared.** A document declared `internal` that actually contains health data will be sent
  wherever `internal` is allowed. The platform cannot detect this. Mitigations are organisational:
  per-corpus declaration where the corpus is homogeneous, and a tenant-side review of what is
  uploaded. **There is no content-based sensitivity classifier, and none is planned in P0.** A
  tenant that expects the platform to notice is mistaken.
- **Over-declared.** Everything marked Sensitive means local-only inference, which on this host
  (8 GB RAM, 4 vCPU, 0 GPU) is slow or unavailable. The honest answer is reduced capability, never a
  silent downgrade to an external provider.

## 5. Provider modes and what each may receive

| Mode | Description | Standard | Personal | Sensitive |
|---|---|---|---|---|
| **A — local** (`A_local`) | inference on the VPS, nothing leaves | yes | yes | **yes, the default** |
| **B — tenant provider** (`B_tenant_provider`) | tenant's own provider contract | if activated | if activated | only with an explicit, logged `tenant_admin` decision |
| **C — platform key** (`C_platform_key`) | operator's key; the provider is the operator's sub-processor | if activated | if activated | only with an explicit, logged `tenant_admin` decision |

Mode identifiers: `services/api/app/llm/modes.py:21`.

Rules that hold in every mode:

1. **No automatic fallback.** Not from local to external, not between providers, not to a provider
   the tenant has not activated. A missing capability, an exhausted budget or a refused endpoint is
   an error, never a reason to substitute.
2. **No silent change of region or retention.** Such a change is a sub-processor change —
   [`07-subprocessors.md`](07-subprocessors.md) §6.
3. **Sensitive data means local embeddings too**, not only local generation. A vector derived from
   Sensitive content carries the sensitivity of its source.
4. Provider API keys are server-side only. They never reach the browser, a log, or a prompt.

## 6. What the code enforces today

**Enforced and tested.** `services/api/app/llm/gateway.py:106` resolves the declared sensitivity and
refuses the call when the content is `SENSITIVE`, the activated provider is not `LOCAL`, and the
call-site authorisation and the activation's own `external_sensitive_authorised` flag are not both
set. It raises `ProviderNotActivated` with `reason_code="sensitive_requires_local"` rather than
choosing another provider. Proved by, in `services/api/tests/security/test_no_provider_fallback.py`:
`test_sensitive_content_refuses_a_non_local_provider`,
`test_unknown_sensitivity_is_treated_as_sensitive_here_too`,
`test_sensitive_reaches_an_external_provider_only_with_both_authorizations`,
`test_sensitive_is_fine_on_a_local_provider`, `test_no_provider_is_active_by_default`,
`test_a_missing_capability_fails_instead_of_switching_provider`,
`test_a_refused_endpoint_is_not_replaced_by_another`.

**A duplicate that is not enforced.** `services/api/app/privacy/service.py:50` defines
`allowed_provider_scope(sensitivity, external_authorised)`, which returns `"local"` for Sensitive
without authorisation. It has **no caller**. The privacy module's README describes privacy as
supplying this constraint to the LLM module; in reality the LLM module implements its own copy. Two
implementations of one rule, free to drift. Tracked in
`services/api/app/privacy/README.md` §4.

**Not enforced.** The requirement in §1 that a **human review** stand between a Sensitive external
result and any consequence for a person is not wired to the sensitivity level. Review flags live in
`services/api/app/policy/`; nothing links "Sensitive went external" to "a review is mandatory". See
[`11-subject-rights-runbook.md`](11-subject-rights-runbook.md) §5.

**Whole-document export (theme `original`, ADR 0022) — enforced and tested.** An export in the
`original` PDF theme ships the uploaded file itself (every page) plus the report, which is the
opposite of "minimal excerpts". `services/api/app/internal_export_source.py` therefore refuses to
serve the source of a document whose sensitivity resolves to Sensitive — including an unknown
level — with 409 `reason_code=source_sensitive`, before any byte is read; the export worker then
fails the export naming `classique` (the report alone, with citations) as the alternative. Standard
and Personal documents may be exported whole, by a requester who may read them now, for an approved
run. Proved by `services/api/tests/transport/test_export_source.py::test_a_sensitive_document_is_never_shipped_whole`.

**Conversational assistant (ADR 0023) — enforced and tested.** A chat about a document is
resolved at that document's sensitivity by the same provider gate (`jobs/run_command.py:
resolve_llm_target`), so a Sensitive document reaches an external provider only with both
authorisations. A chat with no document carries only the user's own words and is resolved at
`confidential` (Personal): a judgement recorded in ADR 0023, not a classification — nothing inspects
what a user types. A frozen (art. 18) or no-longer-readable document is refused before any call
(`document_not_readable`). Proved by `services/api/tests/transport/test_assistant.py`.

**Viewing the original in-app (contract 1.8.0) — maintainer decision, [NEEDS-SIGNOFF per
tenant].** Any user who holds `document:read` on a document may VIEW its whole original PDF in
the application, at any sensitivity, Sensitive included
(`GET /documents/{id}/versions/{vid}/original`). The response is `no-store`, served as a sandboxed
attachment with no filename, so a directly opened URL does not render on the platform's origin
and only the in-app viewer shows it; frozen, erasure-blocked, erased, quarantined and
not-accepted documents are refused. This **differs** from the export `original` theme, which
refuses Sensitive documents (`source_sensitive`): an export is a durable copy that leaves the
platform, while the viewer shows the file to a reader who is already authorised to read its full
text, inside the platform, without keeping a copy. The rule "Sensitive gets minimal excerpts"
therefore applies to what leaves (exports, providers), not to what an authorised reader sees.
Each tenant must confirm this for its Sensitive corpora.

## 7. The tenant_admin decision record

When a tenant authorises Sensitive content to leave the VPS, the record must contain: the date and
time; the person and their role; the provider, model, region, stated retention and training
posture; the document types and sensitivity level concerned; the exact wording displayed at the
moment of the decision; and the expiry or review date.

Stored as an activation record — see [`07-subprocessors.md`](07-subprocessors.md) §3 and the P1 item
in [`README.md`](README.md) §4. The displayed wording matters: a decision taken against an
inaccurate description of the provider is not an informed decision.

## 8. Related

- [`04-legal-basis-register.md`](04-legal-basis-register.md) — the art. 9/10 condition lives there.
- [`07-subprocessors.md`](07-subprocessors.md) — region, retention, training, transfer.
- [`15-national-law.md`](15-national-law.md) — national additions for special categories.
- [`09-retention.md`](09-retention.md) · [`10-erasure.md`](10-erasure.md)
- `services/api/app/llm/README.md` — provider modes and activation.
- [`../spec-index.md`](../spec-index.md) — `08A-D`, `08A-E`.
