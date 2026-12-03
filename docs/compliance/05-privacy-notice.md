# 05 - Privacy notice (art. 13)

> Deployment unit: web, api
> Spec sections: 08A-C, 12
> Phase: P0

**Status: requirements to implement. This document is not a claim of compliance.** It specifies
what the notice must say and supplies draft wording. The published text is approved by the operator
and, for the tenant-facing parts, by each tenant. **[NEEDS-SIGNOFF]** — owner: operator management
for the operator-controller sections; each tenant for its own corpus sections.

Two distinct notices are needed, because there are two controllers:

| Notice | Controller | Audience | Where it appears |
|---|---|---|---|
| **A — Service notice** | the operator | the tenant's users (account holders) | reachable **before login**, and in the Privacy Center |
| **B — Corpus notice** | the tenant | the tenant's users and, via art. 14, people named in documents | the tenant publishes it; [`06-art14-template.md`](06-art14-template.md) |

The platform must serve notice A without authentication. A notice that can only be read after
agreeing to it is not a notice.

## 1. Art. 13 required content

For data collected from the data subject: identity and contact details of the controller and, where
applicable, the representative and the DPO; purposes and legal basis; legitimate interests where
relied on; recipients; third-country transfers and the safeguard; retention period or the criteria
for it; the rights of access, rectification, erasure, restriction, objection and portability; the
right to withdraw consent where consent is the basis; the right to lodge a complaint with a
supervisory authority; whether provision is mandatory and the consequences of not providing; and
the existence of automated decision-making with meaningful information about the logic.

## 2. Notice A — draft wording

Placeholders stay as placeholders. Do not publish with angle brackets in them.

---

### Who is responsible

`<Operator legal entity>`, `<address>`, is responsible for your account, for the security of the
service, and for keeping it running. Contact for data-protection questions:
`<published contact>` (see [`13-dpo-and-eu-representative.md`](13-dpo-and-eu-representative.md)).

Your employer or the organisation that gave you this account — your "tenant" — is responsible for
the documents in it and for why they are analysed. Questions about document content go to them. We
will forward a request about document content to them and tell you that we have.

### What we process about you, and why

| What | Why | Basis |
|---|---|---|
| Account identifier, name, email address, locale, role | to authenticate you and give you the right permissions | `<contract / legitimate interests>` **[NEEDS-SIGNOFF]** |
| Sign-in events, actions you take on documents, the action's outcome | security, audit, and evidence that something happened | `<legal obligation / legitimate interests>` **[NEEDS-SIGNOFF]** |
| A keyed hash of a shortened part of your network address | to investigate abuse without storing your address | `<legitimate interests>` **[NEEDS-SIGNOFF]** |
| Technical measurements: durations, counters, error codes | to keep the service available and to control cost | `<legitimate interests>` **[NEEDS-SIGNOFF]** |

**We do not use your activity to evaluate, rank or score you**, and we do not make it available for
that purpose. Statistics are aggregated. Identifiable access to activity records is limited to the
`auditor` role, and that access is itself recorded.

### What we do not do

- We do not use document content, your questions, or model responses to train any model.
- We do not use your data for advertising.
- We do not reuse one organisation's content for another.
- We do not log document content, excerpts, your questions, prompts, model responses, filenames or
  email addresses. This is enforced by a field allowlist
  (`services/api/app/core/logging/allowlist.py`) and cannot be switched off in production.

### Who else sees it

- `<hosting provider>`, `<backup destination>` — as our sub-processors.
- The AI provider **your organisation has activated**, and only that one. The current list, with
  each one's region and stated retention, is in [`07-subprocessors.md`](07-subprocessors.md) and is
  shown in the Privacy Center. If your organisation activated no external provider, nothing is sent
  to one. There is no automatic fallback to a provider that was not activated.

### How long we keep it

| Data | Kept for |
|---|---|
| Account | while you use the service, then `<30 days>`; your identity is then replaced by a pseudonym in the audit journal |
| Audit and security journal | 12 months |
| Technical logs and traces | 30 days |
| Documents and everything derived from them | set by your organisation, always finite |

Full table: [`09-retention.md`](09-retention.md).

### Your rights

Access, rectification, erasure, restriction, objection, portability, and — where a decision is made
about you by automated means — the right to human intervention, an explanation, and to contest it.

How to exercise them, and what we need to verify who you are without collecting more than
necessary: [`11-subject-rights-runbook.md`](11-subject-rights-runbook.md). We answer within **one
month**; if we need up to two further months we will tell you why, within that first month.

You can lodge a complaint with your supervisory authority. `<Name the authority and link it.>`
**[NEEDS-SIGNOFF]**

### Automated decisions

`<State plainly whether any decision that legally or significantly affects a person is made without
human review. The platform's requirement is that no such decision is taken without a human review
that can change the outcome — see 11-subject-rights-runbook.md §5. If the answer is "none", say so.>`
**[NEEDS-SIGNOFF]**

### Changes

We will publish a dated version of this notice and tell tenants before a change that affects them,
including before adding a sub-processor.

---

## 3. What the Privacy Center must show a signed-in user

Specified in the module contract as `GET /api/v1/privacy/notice` (public) and
`GET /api/v1/privacy/me`. Both are **specified and not implemented**: the OpenAPI document
(`packages/contracts/openapi/api-v1.yaml`) currently defines only the
`/privacy/rights-requests` paths, and no `/privacy/notice` or `/privacy/me` route exists in
`services/api/app/privacy/router.py`.

When built, the Privacy Center must show, per signed-in user:

- this notice, with its version and date;
- the AI provider actually activated for their tenant, with its region, its stated retention, and
  whether it trains on submitted data;
- the retention durations in force for their tenant;
- their own open rights requests with the statutory deadline;
- the sub-processor list;
- a way to open each kind of request.

## 4. Wording rules

- Plain language. No "we may share your data with partners".
- Never promise a capability the platform does not have. If erasure from backups happens by expiry
  and replay rather than immediate deletion, say that — see [`10-erasure.md`](10-erasure.md) §6.
- Name the provider; "an AI partner" is not a recipient category a person can act on.
- Keep every published version. A notice is evidence of what a person was told on a date.

## 5. Related

- [`06-art14-template.md`](06-art14-template.md) — for people who never saw this notice.
- [`07-subprocessors.md`](07-subprocessors.md) · [`09-retention.md`](09-retention.md) ·
  [`11-subject-rights-runbook.md`](11-subject-rights-runbook.md) ·
  [`13-dpo-and-eu-representative.md`](13-dpo-and-eu-representative.md)
- [`../spec-index.md`](../spec-index.md) — `08A-C`, `12`.
