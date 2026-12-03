# 13 - DPO (art. 37) and EU representative (art. 27) assessment

> Deployment unit: n-a
> Spec sections: 08A-K
> Phase: P0

**Status: requirements to implement. This document is not a claim of compliance, and neither
assessment below is COMPLETED.** Whether a DPO must be designated, and whether an art. 27
representative is required, are legal determinations about the operator's and each tenant's own
circumstances. **[NEEDS-SIGNOFF]** — owner: operator management with legal advice; each tenant for
itself.

## 1. DPO assessment (art. 37)

A DPO must be designated where:

- (a) the processing is carried out by a **public authority or body**, except courts acting
  judicially;
- (b) the core activities consist of processing operations which, by their nature, scope or purposes,
  require **regular and systematic monitoring of data subjects on a large scale**; or
- (c) the core activities consist of processing **art. 9 special categories on a large scale**, or
  art. 10 criminal-offence data on a large scale.

### For the operator

| Criterion | Provisional reading | Decision |
|---|---|---|
| (a) public authority | `<no, unless the operator is one>` | **[NEEDS-SIGNOFF]** |
| (b) regular and systematic monitoring on a large scale | the operator's **core activity** is supplying a platform, not monitoring people; account and audit data is operational | **[NEEDS-SIGNOFF]** |
| (c) art. 9 or art. 10 on a large scale | the operator processes **as a processor**, on tenant instructions; whether a processor's core activity "consists of" such processing depends on the corpora it actually hosts. If tenants routinely upload medical or disciplinary files at scale, this becomes arguable | **[NEEDS-SIGNOFF]** |

**Provisional reading: not clearly mandatory, and genuinely arguable under (c).** Two points the
operator should weigh rather than dismiss:

1. A document intelligence platform does not control what its tenants upload. "We only process what
   we are given" does not resolve criterion (c) if what it is given is, in substance, special
   categories at scale.
2. Designating a DPO voluntarily is permitted and is often cheaper than defending the absence of
   one. Where a DPO is designated voluntarily, **all the art. 37–39 obligations apply** — it is not a
   title without consequences.

### For a tenant

A tenant processing art. 9 data at scale in its corpus will frequently meet (c) in its own right,
independently of the operator. The operator should say so during onboarding rather than let a tenant
assume the platform's arrangements cover it.

### Art. 38–39, if a DPO is designated

- Involved in all data-protection matters, in good time, with the resources and access to do the
  job.
- No instructions on how to perform the tasks; no dismissal or penalty for performing them; reports
  to the highest management level.
- No conflict of interest: the DPO cannot determine the purposes and means of the processing they
  supervise, so a CTO, head of security or product owner is not eligible.
- Tasks: inform and advise; monitor compliance; advise on and monitor DPIAs; cooperate with the
  supervisory authority; act as the contact point for the authority and for data subjects.
- The designation and contact details are **published** and **communicated to the supervisory
  authority**.

| Field | Value |
|---|---|
| DPO designated | `<yes/no>` **[NEEDS-SIGNOFF]** |
| Name / function | `<to be completed>` |
| Contact point published at | `<to be completed>` |
| Notified to the supervisory authority on | `<date>` |
| Conflict-of-interest check recorded | `<yes/no>` |

## 2. EU representative assessment (art. 27)

An art. 27 representative is required where a controller or processor is **not established in the
Union** but art. 3(2) still applies — that is, where it offers goods or services to data subjects in
the Union, or monitors their behaviour.

Exempt: processing that is occasional, does not include large-scale special-category or art. 10
processing, and is unlikely to result in a risk; and public authorities.

| Question | Answer | Consequence |
|---|---|---|
| Is the operator established in the EU/EEA? | `<yes/no>` **[NEEDS-SIGNOFF]** | if yes, no representative is needed |
| If not, does it offer the service to data subjects in the Union? | `<yes/no>` | if yes, art. 3(2)(a) applies |
| If not, does it monitor the behaviour of data subjects in the Union? | `<no — the platform does not monitor behaviour>` | |
| Does the occasional-processing exemption apply? | `<unlikely for a hosted service>` | a continuously available service is not occasional |
| Representative appointed | `<yes/no>` | must be in a Member State where the data subjects are |

This is the point at which the operator's place of establishment decides the answer, which is why
[`15-national-law.md`](15-national-law.md) exists and must be completed alongside this document. An
operator established outside the EU/EEA that serves EU tenants should assume a representative is
required until advised otherwise.

| Field | Value |
|---|---|
| Representative required | `<yes/no>` **[NEEDS-SIGNOFF]** |
| Representative entity and address | `<to be completed>` |
| Mandate signed on | `<date>` |
| Named in the privacy notice | `<yes/no>` — required; see [`05-privacy-notice.md`](05-privacy-notice.md) |
| Named in the art. 30 records | `<yes/no>` — required; see [`01-records-of-processing.md`](01-records-of-processing.md) |

A representative is mandated in writing, is addressed by data subjects and authorities in addition to
or instead of the controller, and must keep a copy of the art. 30 records available.

## 3. The confidentiality contact — required either way

**Independently of whether a DPO is mandatory, a published contact point for data-protection
questions is required.** Art. 13 and 14 both oblige the controller to give contact details, and a
data subject cannot exercise a right against an organisation with no address.

| Field | Value |
|---|---|
| Published contact | `<to be completed>` **[NEEDS-SIGNOFF]** |
| Where published | privacy notice (before login), Privacy Center, `.github/SECURITY.md` |
| Who monitors it | `<role>` |
| Response target | acknowledge within `<n>` working days; substantive answer within the statutory month |
| Confidentiality | messages may contain personal data, are treated as confidential, and access is limited to the named role |

The channel must not require an account: a person named inside a tenant document has no account and
is precisely the person most likely to need it.

Security vulnerability reports have their own channel in `.github/SECURITY.md`, which also points at
`docs/compliance/` for the breach notification procedure —
[`14-breach-register.md`](14-breach-register.md).

## 4. Supervisory authority

| Field | Value |
|---|---|
| Lead supervisory authority for the operator | `<to be completed>` **[NEEDS-SIGNOFF]** |
| Basis for that determination (main establishment) | `<to be completed>` |
| Non-EU operator: authority of each representative's Member State | `<to be completed>` |
| Breach notification channel and reference | `<to be completed>` — needed before an incident, not during one |
| Where named for data subjects | privacy notice, rights-request answers, refusal letters |

Establish the breach notification channel **before** it is needed. Finding the form during hour one
of a 72-hour clock is a predictable and avoidable loss of time —
[`../runbooks/11-data-breach-response.md`](../runbooks/11-data-breach-response.md).

## 5. Review triggers

A change in the operator's place of establishment; the first tenant established in a new
jurisdiction; a material shift in the mix of corpora toward special categories; appointing or losing
a DPO; a change of representative; a change in the operator's national law.

## 6. Related

- [`01-records-of-processing.md`](01-records-of-processing.md) — where the DPO and representative are
  named.
- [`05-privacy-notice.md`](05-privacy-notice.md) — the published contact and the authority.
- [`12-dpia-screening.md`](12-dpia-screening.md) — the DPO advises on the DPIA.
- [`14-breach-register.md`](14-breach-register.md) · [`15-national-law.md`](15-national-law.md)
- [`../spec-index.md`](../spec-index.md) — `08A-K`.
