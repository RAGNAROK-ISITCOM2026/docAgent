# 15 - The operator's national law

> Deployment unit: n-a
> Spec sections: 08A-A, 08A-E, 08A-J
> Phase: P0

**Status: requirements to implement. This document is not a claim of compliance and it is not legal
advice.** It is the checklist of what must be determined about the operator's own national law, plus
a question frame for the example named in [`README.md`](README.md) line 15. **Nothing below is
completed.** **[NEEDS-SIGNOFF]** — owner: operator management, with a lawyer qualified in the
jurisdiction of establishment.

## 1. Three layers stack

The GDPR is not the only instrument that applies:

1. the GDPR, where it applies under art. 3;
2. the national law of the operator's establishment, which applies regardless of the GDPR;
3. Member State specifications where the GDPR leaves room — art. 9(4) special categories, art. 10
   criminal-offence data, art. 88 employment, art. 89 research, the minimum age of consent.

A platform that satisfies the GDPR and ignores layer 2 is still unlawful in its home jurisdiction.

## 2. Determination

| Question | Answer | Consequence |
|---|---|---|
| Operator's place of establishment | `<to be completed>` **[NEEDS-SIGNOFF]** | decides which national law is layer 2 |
| Does the GDPR apply under art. 3(1) (establishment in the Union)? | `<yes/no>` | |
| Does it apply under art. 3(2) (offering to, or monitoring, subjects in the Union)? | `<yes/no>` | if yes, an art. 27 representative is likely required — [`13-dpo-and-eu-representative.md`](13-dpo-and-eu-representative.md) §2 |
| National data-protection law of establishment | `<name the instrument and its date>` | |
| National supervisory authority | `<name>` | |
| Registration, declaration or **prior authorisation** required before processing? | `<yes/no>` | **can be a hard blocker** — see §4 |
| Cross-border transfer restrictions under national law | `<yes/no>` | may be stricter than the GDPR's |
| Data localisation requirement | `<yes/no>` | would constrain hosting and backup region |
| Sector rules (health, finance, legal, public sector) | `<list>` | may impose retention floors or secrecy duties |
| Breach notification duty, deadline and authority under national law | `<...>` | may be **shorter than 72 hours**, or to a different body |
| Employee-monitoring and works-council duties | `<...>` | relevant to the activity-log rules in [`09-retention.md`](09-retention.md) §5 |
| Minimum retention floors (accounting, tax, employment) | `<...>` | a floor conflicts with erasure and creates a legal hold — [`10-erasure.md`](10-erasure.md) §7 |

## 3. Question frame — the Tunisian example

[`README.md`](README.md) line 15 names Tunisian data-protection law as the example, because the
operator may be established in Tunisia. The frame below is **the set of questions to answer**, not
the answers. Nobody should rely on a summary written by an engineer.

| Point to establish | Why it matters here |
|---|---|
| The instrument in force, and any amendment or successor | the baseline obligations |
| Whether **prior authorisation or declaration** is required before processing personal data, and whether special categories need separate authorisation | if authorisation is required, **no real document may be processed until it is granted** — a launch blocker, not a documentation task |
| The national authority, its filing procedure and its timescales | must be known before launch, not during an incident |
| Rules on **cross-border transfer** of personal data out of the country, and whether authorisation is needed | directly constrains mode B and mode C providers, off-VPS backup, and externalised observability — [`07-subprocessors.md`](07-subprocessors.md) |
| Breach notification duty, its deadline and its recipient | may run alongside, and shorter than, the GDPR's 72 hours — [`14-breach-register.md`](14-breach-register.md) |
| Special-category and health-data rules | may be stricter than art. 9, and may forbid some processing outright — [`08-data-sensitivity-policy.md`](08-data-sensitivity-policy.md) |
| Employee-data and monitoring rules | constrains the audit journal and activity records |
| Retention floors and professional secrecy duties | create legal holds that suspend erasure |
| Penalties and enforcement practice | informs how much residual risk is tolerable |

**[NEEDS-SIGNOFF]** — every row. An operator established elsewhere replaces this section with the
equivalent for its own jurisdiction and keeps the question set.

## 4. The authorisation blocker

If the operator's national law requires a declaration or a prior authorisation before processing
personal data, that authorisation is a **precondition for processing real documents**, exactly like
the art. 28 contract and the DPIA screening. It belongs on the launch gate in
[`02-role-matrix.md`](02-role-matrix.md) §6, and it cannot be satisfied by a code change or a
documentation sprint.

| Gate item | Status |
|---|---|
| National registration or authorisation obtained | `<not determined>` **[NEEDS-SIGNOFF]** |
| Reference and date | `<...>` |
| Scope covered by it | `<...>` |
| Renewal or review date | `<...>` |

## 5. Where national law changes a platform behaviour

When a determination in §2 or §3 lands it may change what the platform must do, not only what the
dossier says. Record the consequence so it reaches engineering:

| Determination | Platform consequence | Where it lands |
|---|---|---|
| A retention floor applies to a document type | that type gets a minimum duration, and erasure is suspended with a reason and an end date | [`09-retention.md`](09-retention.md), [`10-erasure.md`](10-erasure.md) §7 — the legal-hold mechanism is **not implemented** |
| Transfer out of the country is restricted or needs authorisation | modes B and C may be unavailable; off-VPS backup and observability may be unavailable | [`07-subprocessors.md`](07-subprocessors.md), [`08-data-sensitivity-policy.md`](08-data-sensitivity-policy.md) |
| A data localisation rule applies | hosting and backup region are fixed | [`../architecture/README.md`](../architecture/README.md) |
| A breach deadline shorter than 72 hours applies | the runbook's clock changes | [`14-breach-register.md`](14-breach-register.md) §2 |
| Special categories need an additional condition | the corpus is blocked until it is recorded | [`04-legal-basis-register.md`](04-legal-basis-register.md) |
| Employee-monitoring restrictions apply | activity-log scope and access narrow further | [`09-retention.md`](09-retention.md) §5 |

The legal-hold row is worth stating twice: a national retention floor **cannot currently be recorded
against a rights request**, because no legal-hold state exists in the code. If a floor applies, the
platform cannot represent it and the suspension would be organisational only.

## 6. Tenant-side national law

Each tenant has its own establishment and its own layer 2. A tenant in a different jurisdiction may
face stricter rules than the operator — on employee data, health data, or transfers — and the
operator should ask rather than assume. The tenant records the answer in its own art. 30 record
([`01-records-of-processing.md`](01-records-of-processing.md) §5).

## 7. Review triggers

A change in the operator's place of establishment; an amendment to the national instrument; a new
tenant in a new jurisdiction; a new transfer destination; a new sector of corpus (health, legal,
public sector); any accepted ADR that moves data between countries.

## 8. Related

- [`02-role-matrix.md`](02-role-matrix.md) §6 — the launch gate this document feeds.
- [`07-subprocessors.md`](07-subprocessors.md) — transfer analyses.
- [`08-data-sensitivity-policy.md`](08-data-sensitivity-policy.md) — art. 9/10 national conditions.
- [`13-dpo-and-eu-representative.md`](13-dpo-and-eu-representative.md) — establishment decides both
  assessments.
- [`14-breach-register.md`](14-breach-register.md) — national notification duties.
- [`../runbooks/11-data-breach-response.md`](../runbooks/11-data-breach-response.md) — cites this
  document for additional or shorter obligations.
- [`../spec-index.md`](../spec-index.md) — `08A-A`, `08A-E`, `08A-J`.
