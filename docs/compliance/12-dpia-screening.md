# 12 - DPIA screening (art. 35)

> Deployment unit: n-a
> Spec sections: 08A-K
> Phase: P0

**Status: requirements to implement. This document is not a claim of compliance, and the screening
below is NOT COMPLETED.** It is the questionnaire plus a provisional engineering assessment. The
conclusion — whether a full DPIA is required — is a controller decision taken with legal advice.
**[NEEDS-SIGNOFF]** — owner: each tenant as controller, with the operator supplying the technical
facts; the operator separately for its own controller-side processing.

**This screening must be completed before the first real document is processed.** Art. 35(1)
requires an assessment where processing is likely to result in a high risk to the rights and
freedoms of natural persons, and art. 35(3) makes it mandatory in three cases.

## 1. Who screens what

| Processing | Controller | Screening owner |
|---|---|---|
| A tenant's document corpus | the tenant | the tenant, per corpus **[NEEDS-SIGNOFF per tenant]** |
| Accounts, authentication | the operator | the operator **[NEEDS-SIGNOFF]** |
| Security and audit journal | the operator | the operator **[NEEDS-SIGNOFF]** |

A screening is per corpus, not per platform. One tenant analysing published price lists and another
analysing medical files do not share a risk profile.

## 2. The art. 35(3) mandatory cases

| Case | Applies here? | Reasoning |
|---|---|---|
| (a) Systematic and extensive **evaluation of personal aspects** by automated processing, including profiling, on which decisions are based that produce legal effects or similarly significantly affect the person | **depends on the corpus and the workflow** | the platform extracts, structures and analyses document content with LLM agents; if a tenant uses a finding to decide about a person — eligibility, employment, a claim — this case is engaged |
| (b) Processing on a **large scale** of art. 9 special categories or art. 10 criminal-offence data | **depends on the corpus** | a corpus of medical, disciplinary or legal files engages this; scale is assessed on volume, range of data, number of subjects, duration and geographic extent |
| (c) Systematic **monitoring of a publicly accessible area** on a large scale | no | the platform does not monitor physical spaces |

If (a) or (b) is engaged, a **full DPIA is mandatory**, not optional.

## 3. Screening questionnaire

Complete one per corpus. "Yes" answers accumulate toward a full DPIA.

| # | Question | Answer | Notes |
|---|---|---|---|
| 1 | Does the corpus contain art. 9 special categories? | `<yes/no>` | if yes, record the art. 9(2) condition in [`04-legal-basis-register.md`](04-legal-basis-register.md) |
| 2 | Does it contain art. 10 criminal-offence data? | `<yes/no>` | |
| 3 | Is it processed on a large scale? | `<yes/no>` | state volume, subjects, duration |
| 4 | Are the data subjects **vulnerable** (employees, patients, children, applicants)? | `<yes/no>` | employees are vulnerable because of the power imbalance |
| 5 | Is any **decision affecting a person** taken from the output? | `<yes/no>` | if yes, §2(a) likely applies |
| 6 | Is there **automated decision-making without human review**? | `<yes/no>` | the platform's own rule forbids this — [`11-subject-rights-runbook.md`](11-subject-rights-runbook.md) §4 |
| 7 | Is the data **matched or combined** from several sources? | `<yes/no>` | |
| 8 | Is data processed **without the subject's knowledge** — i.e. people named inside documents? | **yes, normally** | the usual case; [`06-art14-template.md`](06-art14-template.md) |
| 9 | Is an **innovative technology** used? | **yes** | LLM agents and vector retrieval over document content |
| 10 | Is data **transferred outside the EU/EEA**? | `<yes/no>` | one row per provider in [`07-subprocessors.md`](07-subprocessors.md) |
| 11 | Is **content sent to a third-party AI provider**? | `<yes/no>` | mode B or C; mode A sends nothing |
| 12 | Does the provider **train on submitted data**? | `<yes/no>` | if yes, the purpose exceeds the register and is not permitted |
| 13 | Does the processing **prevent subjects from exercising a right** or using a service? | `<yes/no>` | |
| 14 | Is **RAG enabled**, creating vectors? | `<yes/no>` | vectors are personal data with the same ACL, retention and erasure |

Question 8 answers "yes" for essentially every document corpus, and 9 answers "yes" for the platform
as designed. Two criteria met is the threshold most supervisory authorities treat as indicating a
likely high risk. **A tenant should therefore expect a full DPIA to be the norm rather than the
exception**, and the screening exists to document the reasoning, not to avoid the DPIA.

## 4. Provisional engineering assessment

The operator's technical input. **Not** the screening conclusion.

**Risk factors inherent to the design**

- Document content is of unknown composition. The platform cannot determine whether a file contains
  art. 9 data; the sensitivity level is a declaration, and there is no content classifier
  ([`08-data-sensitivity-policy.md`](08-data-sensitivity-policy.md) §4).
- People named inside documents are data subjects who were never informed by default.
- LLM output can be wrong in ways that look authoritative — a risk to the person the document is
  about, not merely a quality problem.
- Vectors derived from content are personal data and are easy to forget in an erasure.
- A single VPS concentrates every store, so one compromise reaches everything.

**Mitigations that are implemented and tested**

| Mitigation | Evidence |
|---|---|
| Tenant isolation evaluated before anything else; 404 rather than 403 so existence does not leak | `services/api/app/policy/acl.py:69`; `services/api/tests/security/test_inter_tenant.py`, `test_404_not_403.py` |
| Unknown sensitivity resolves to Sensitive | `services/shared/docagent_shared/evidence.py:33`; `test_no_provider_fallback.py::test_unknown_sensitivity_is_treated_as_sensitive_here_too` |
| Sensitive content refused to a non-local provider; no fallback to another provider | `services/api/app/llm/gateway.py:106`; seven tests in `test_no_provider_fallback.py` |
| No provider active by default | `test_no_provider_is_active_by_default` |
| Content, prompts, responses, filenames and emails cannot be logged — a field allowlist, not a filter | `services/api/app/core/logging/allowlist.py`; eleven tests in `test_log_allowlist.py` |
| No antivirus verdict means the document stays quarantined | `services/api/app/documents/quarantine.py`; `test_quarantine.py` |
| No retention duration may be unlimited | `services/api/app/privacy/retention.py:56`; `test_no_retention_duration_is_unlimited` |
| Erasure cannot be reported complete without per-store proof | `services/api/app/privacy/rights.py:113`; ten tests in `test_privacy_erasure.py` |
| Off-VPS transfer gated on DPA, region, encryption and proven-erasure attestations | `scripts/backup-run.sh:126`; `infra/compose/compose.obs-external.yaml:33` |
| Tenant-supplied endpoints: HTTPS only, private and metadata addresses refused | `test_ssrf.py` |
| Whole-document export (theme `original`, ADR 0022): Sensitive/unknown refused; ACL, freeze and open erasure re-checked before and after the read; active content stripped from the copy; held 7 days in `export_artifacts` | `services/api/app/internal_export_source.py`; `test_export_source.py`; `services/worker-agent/export/tests/test_pdf_original.py` |

**New data flow to weigh (2026-12-08, ADR 0022).** The `original` export theme moves a full copy of
an uploaded PDF (Standard or Personal only) from object storage, through the API, to the
`worker-export` container (memory only), and stores the resulting artefact — which contains every
source page — in `export_artifacts.content` for 7 days, downloadable by the requester. The copy is
erased with the document (`packages/db/schema/erasure.md`, `export_artifacts`). Nothing leaves the
VPS and no sub-processor is added, but the whole file now reaches a second store and a second
container; a screener should count it as an additional disclosure path to the requester.

**New data flow to weigh (2026-12-08, ADR 0023).** The conversational assistant sends to the
tenant's activated provider (Anthropic, platform key — the same sub-processor and region as agent
runs): the user's message, up to 10 previous turns of the SAME conversation and the same document
(each turn's document re-checked as readable and not frozen), up to 24 000 characters of that
document if the user may read it at that moment, the user's role names and the document id.
Turns are stored in `assistant_messages`: `expires_at = created_at + 7 days` is CHECK-capped and
every read excludes expired rows, but **physical deletion depends on the retention purge job,
which is not scheduled** (gap below), so expired rows remain on disk until it runs. Erasure by
document and by subject is planned and proven on NOT NULL keys (`document_id`, `owner_user_id`).
Replies are not human-reviewed and can only propose an action the user must click. Free text typed
by users is unclassified: a screener should count chat as a channel through which special-category
data can reach the provider. **Open item:** the legal basis and purpose for chat processing have
not been validated; the operator and each tenant must record them before real use.

**New read path (2026-12-08, contract 1.8.0).** Original uploaded PDFs are now viewable in-app
by any user who may read the document (any sensitivity, by maintainer decision), through
`GET /documents/{id}/versions/{vid}/original`: `document:read` checked before and after the read,
the version digest verified, frozen (art. 18), erasure-blocked, erased, quarantined and
not-accepted documents refused; served `no-store` as a sandboxed attachment without a filename.
The route logs `document_id`, `version_id` and `byte_count` (identifiers and a count, never the
bytes, a digest or a filename). No new store and no new recipient. For **Sensitive** documents
the access to the whole file widens from the OCR worker only (the export `original` theme refuses
Sensitive) to every user with `document:read`; a screener should weigh this per Sensitive corpus.

**Mitigations that are specified but NOT implemented** — the residual risks a DPIA must weigh. They
must not be presented as controls:

| Gap | Consequence for the assessment |
|---|---|
| No retention purge job | nothing is deleted on schedule; art. 5(1)(e) cannot be demonstrated |
| No erasure execution across stores | an erasure request cannot actually be fulfilled |
| An open erasure or restriction blocks nothing (flag computed, never consumed) | art. 18 restriction is ineffective |
| Legal-basis gate satisfied by a client-supplied string | a corpus with no real basis can leave quarantine |
| Access, portability and objection requests auto-report as completed | art. 15/20/21 deadlines are not tracked |
| No art. 19 recipient notification | recipients of an export are not told of an erasure |
| No art. 22 review linkage | nothing guarantees the human review the policy requires |
| No legal-hold mechanism | a retention obligation cannot be recorded against a request |
| End-to-end erasure never executed against a live stack | the erasure claim is untested **[NEEDS-HOST]** |

Each gap is an open P0 or P1 item in `services/api/app/privacy/README.md` §4.

## 5. If a full DPIA is required

Art. 35(7) requires: a systematic description of the processing and its purposes; an assessment of
necessity and proportionality; an assessment of the risks to rights and freedoms; and the measures
envisaged to address those risks, including safeguards and security measures. Seek the views of data
subjects or their representatives where appropriate (art. 35(9)), and the DPO's advice where one is
appointed (art. 35(2)).

Where the residual risk remains high after mitigation, **art. 36 prior consultation** with the
supervisory authority is required before processing starts.

## 6. Conclusion

**Screening conclusion: NOT YET REACHED.** No corpus has been screened, and no real document should
be processed until one has.

| Corpus | Criteria met | Full DPIA required | Decided by | Date |
|---|---|---|---|---|
| `<to be completed>` | `<n>` | `<yes/no>` | `<name>` | `<date>` |

**[NEEDS-SIGNOFF]**

## 7. Re-screening triggers

A new store, column, provider, region or sub-processor; a new document type or purpose; enabling RAG;
a change of provider mode; a new automated decision; any accepted ADR that moves data off the VPS —
see [`../runbooks/14-move-qdrant-or-observability.md`](../runbooks/14-move-qdrant-or-observability.md),
which requires this screening to be updated before activation.

## 8. Related

- [`01-records-of-processing.md`](01-records-of-processing.md) ·
  [`04-legal-basis-register.md`](04-legal-basis-register.md) ·
  [`07-subprocessors.md`](07-subprocessors.md) ·
  [`08-data-sensitivity-policy.md`](08-data-sensitivity-policy.md) ·
  [`13-dpo-and-eu-representative.md`](13-dpo-and-eu-representative.md)
- [`../spec-index.md`](../spec-index.md) — `08A-K`.
