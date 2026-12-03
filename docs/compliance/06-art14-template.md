# 06 - Art. 14 template: informing people named inside documents

> Deployment unit: n-a
> Spec sections: 08A-C
> Phase: P0

**Status: requirements to implement. This document is not a claim of compliance.** The template
below is supplied by the operator for the **tenant** to adapt and send. The tenant is the
controller for its documents, so the tenant decides whether, when and how to inform, and bears the
consequence of not doing so. **[NEEDS-SIGNOFF per tenant]** — owner: the tenant's controller
contact.

## 1. Why this document exists

Art. 14 applies when personal data was **not obtained from the data subject**. In a document
intelligence platform that is the normal case: a supplier invoice names a supplier's employee, a
contract names a counterparty, a report names a patient or a tenant's customer. None of those
people uploaded anything, and none of them saw the service notice in
[`05-privacy-notice.md`](05-privacy-notice.md).

The uploader's consent does not cover them — see
[`04-legal-basis-register.md`](04-legal-basis-register.md) §4. Their data still needs a basis, and
they still need information.

## 2. What art. 14 requires

The controller's identity and contact details, the representative and DPO where applicable; the
purposes and the legal basis; legitimate interests where relied on; the categories of personal
data; recipients; third-country transfers and the safeguard; the retention period or the criteria;
the rights (access, rectification, erasure, restriction, objection, portability); the right to
withdraw consent where applicable; the right to complain to a supervisory authority; **the source
of the data**; and the existence of automated decision-making with meaningful information about the
logic.

**Timing.** Within a reasonable period and at the latest **one month** after obtaining the data; or
at the first communication with the person if that comes sooner; or, if disclosure to another
recipient is envisaged, at the latest when first disclosed.

## 3. The exemptions, and how not to over-rely on them

Art. 14(5) removes the obligation where:

- (a) the person already has the information;
- (b) provision proves **impossible** or would involve a **disproportionate effort**, or where
  providing it would make the purpose impossible to achieve — in which case the controller must take
  **appropriate measures to protect the person's rights**, including making the information
  **publicly available**;
- (c) obtaining or disclosure is expressly laid down by law with appropriate safeguards;
- (d) the data is covered by a professional secrecy obligation regulated by law.

Point (b) is the one tenants reach for, and it is narrower than it looks. "We do not have their
email address" is not automatically disproportionate effort — the usual answer is a **public notice**
plus a route to exercise rights, not silence. A tenant relying on (b) should record the assessment:
what was considered, why it was disproportionate, and which appropriate measure replaced individual
notice. The template in §5 is that public notice.

**[NEEDS-SIGNOFF]** — the exemption assessment is a legal judgement, per corpus, by the tenant.

## 4. Template — individual notice

For use when the person's contact details are known. Synthetic placeholders throughout.

---

**Information about the processing of your personal data**

`<Tenant legal entity>`, `<address>`, is the controller. Contact for data-protection questions:
`<tenant contact>`. `<If a DPO is appointed, name the contact point.>`

**Where your data came from.** We received it in a document provided by `<category of source — for
example "your employer", "a supplier", "a public register">`. We did not obtain it from you.

**What we hold.** `<Categories — for example: your name, your professional contact details, your
role, and the content of the document in which you are named.>`

**Why.** `<The specific purpose — for example "to reconcile invoices against purchase orders". Not
"business purposes".>`

**On what basis.** `<Art. 6 basis.>` `<If legitimate interests: state the interest and note that a
balancing assessment is available on request.>`

**Who processes it for us.** `<Operator legal entity>` provides the platform as our processor, and
`<name the activated AI provider, or state "no external AI provider is used">`.
`<If a provider is outside the EU/EEA: name the country and the safeguard.>`

**How long.** `<Finite period, and the event the clock starts from.>`

**Your rights.** You may request access to your data, correction, erasure, restriction of
processing, and you may object to the processing. You may ask for a copy in a portable format.
Write to `<tenant contact>`. We will answer within **one month**; if we need longer, up to two
further months, we will tell you why within that first month.

`<If automated decision-making applies: describe it, and state the right to human intervention, to
an explanation, and to contest the outcome. If it does not, state that no decision affecting you is
taken by automated means without human review.>`

You may lodge a complaint with `<supervisory authority>`.

---

## 5. Template — public notice, when individual notice is exempt

For publication on the tenant's website when art. 14(5)(b) is relied on.

---

**Notice to persons named in documents we process**

`<Tenant legal entity>` analyses business documents — `<categories: invoices, contracts,
correspondence>` — using a document intelligence platform operated by our processor,
`<operator legal entity>`.

Those documents may contain personal data about people who did not provide it to us directly:
`<categories of people>`. We process it for `<specific purposes>`, on the basis of
`<art. 6 basis>`. The data comes from `<categories of source>`.

We keep it for `<finite period>`. `<Recipients, including the activated AI provider and its
region, or a statement that no external provider is used.>`

We have not contacted each person individually because `<state the reason relied on under
art. 14(5)(b)>`. This notice, and the route to exercise your rights below, are the measures we have
taken to protect your rights instead.

To ask what we hold about you, to correct it, to have it erased, to restrict its use, or to object:
`<tenant contact>`. We answer within one month. You may complain to `<supervisory authority>`.

Version `<n>`, published `<date>`.

---

## 6. Special categories and criminal-offence data

If the document may contain art. 9 data (health, racial or ethnic origin, political opinions,
religious or philosophical beliefs, trade-union membership, genetic or biometric data, sex life or
sexual orientation) or art. 10 criminal-offence data, the notice must not be the only control. The
tenant needs an art. 9 condition or an art. 10 basis recorded in
[`04-legal-basis-register.md`](04-legal-basis-register.md), and the corpus is treated as Sensitive
under [`08-data-sensitivity-policy.md`](08-data-sensitivity-policy.md) — which means local
inference and local embeddings by default.

## 7. What the platform does and does not help with

**Does:** keeps a document's sensitivity level and basis reference with the document; keeps
retention finite; blocks a corpus with no basis reference from leaving quarantine
(`services/api/app/documents/quarantine.py:83` — but see
[`04-legal-basis-register.md`](04-legal-basis-register.md) §5 for how weak that check currently
is); keeps content out of logs.

**Does not:** identify who is named inside a document, find their contact details, send a notice,
or track whether one was sent. There is no art. 14 notification feature, and none is planned in P0.
Informing people is the tenant's own workflow. A tenant that assumes the platform does it is
mistaken.

## 8. Related

- [`04-legal-basis-register.md`](04-legal-basis-register.md) — the basis for third-party data.
- [`05-privacy-notice.md`](05-privacy-notice.md) — the notice for account holders.
- [`08-data-sensitivity-policy.md`](08-data-sensitivity-policy.md) ·
  [`11-subject-rights-runbook.md`](11-subject-rights-runbook.md)
- [`../spec-index.md`](../spec-index.md) — `08A-C`.
