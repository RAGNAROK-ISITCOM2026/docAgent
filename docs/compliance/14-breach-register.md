# 14 - Breach register and the 72-hour procedure (art. 33, art. 34)

> Deployment unit: n-a
> Spec sections: 08A-J
> Phase: P0

**Status: requirements to implement. This document is not a claim of compliance.** It defines the
register, the notification duties and the record template. **The register below is empty, and the
annual procedure test has never been run.** **[NEEDS-SIGNOFF]** for the notification contacts and
the authority reference; **[NEEDS-HOST]** for the rehearsal.

The operational procedure — preserve, scope, contain, notify, remediate, record — is
[`../runbooks/11-data-breach-response.md`](../runbooks/11-data-breach-response.md). This document is
the **register and the legal duties**; that runbook is what you execute at 03:00. Read this one
first, now, rather than then.

## 1. What a breach is

Art. 4(12): a breach of security leading to the accidental or unlawful destruction, loss,
alteration, unauthorised disclosure of, or access to, personal data.

Three categories, all notifiable:

- **Confidentiality** — unauthorised disclosure or access.
- **Integrity** — unauthorised alteration.
- **Availability** — accidental or unlawful destruction or loss, including loss of access. An
  unrecoverable backup or a destroyed volume is a breach, not merely an outage.

Platform-specific examples, each a candidate breach: a confirmed cross-tenant read; personal data
found in logs, traces or metric labels, especially if it shipped off the VPS; content sent to a
provider the tenant never activated; a restore that resurrected erased data; an erasure reported
complete that was not; a forged identity header accepted; a secret in a log.

## 2. The two clocks

| Duty | Who | Deadline | Trigger |
|---|---|---|---|
| Processor notifies the controller | operator → tenant | **without undue delay** | awareness |
| Controller notifies the supervisory authority | controller | **72 hours** from awareness, unless the breach is unlikely to result in a risk | awareness |
| Controller informs data subjects | controller | **without undue delay** | where the risk is **high** |

**Awareness starts the clock**, not confirmation, not escalation, not the end of the investigation.
Awareness means a responsible person knew there was a reasonable likelihood that a breach had
occurred. Write that timestamp down in the first five minutes; it cannot be reconstructed later.

As **processor** the operator has no 72-hour duty of its own and no discretion either: it notifies
the tenant without undue delay and does not decide on the tenant's behalf whether the risk is
notifiable. As **controller** for accounts, security and operations, the operator holds the 72-hour
duty itself.

A notification may be made **in phases** where the information is not all available (art. 33(4)).
Phasing is explicitly permitted; silence past 72 hours is not. A late notification must be
accompanied by reasons for the delay.

## 3. Register — art. 33(5)

Art. 33(5) requires the controller to document **all** breaches, including those not notified, with
the facts, the effects and the remedial action. The register is the evidence of that documentation,
and an authority may ask for it.

**Entries: none.** No breach has been recorded.

| # | Ref | Aware at (UTC) | Category | Tenants affected | Subjects affected | Data categories | Notified authority | Notified tenant | Subjects informed | Risk assessment | Closed |
|---|---|---|---|---|---|---|---|---|---|---|---|
| — | — | — | — | — | — | — | — | — | — | — | — |

**The register itself must contain no document content, no excerpt, and no personal data beyond what
is strictly needed to describe the breach.** Refer to affected records by identifier or by count. A
breach register that quotes the leaked data is a second copy of the leak.

Storage: `breach_register` is **specified and not implemented** — no such table exists in
`packages/db/migrations/versions/`. Until it does, the register is this document plus the incident records in
§5, kept wherever the operator keeps its evidence. That is a P0 gap recorded in
`services/api/app/privacy/README.md` §4 and acknowledged at
[`../runbooks/11-data-breach-response.md`](../runbooks/11-data-breach-response.md) line 9.

## 4. Notification content

### To the supervisory authority (art. 33(3))

1. The nature of the breach, including where possible the categories and approximate number of data
   subjects and of personal data records concerned.
2. The name and contact details of the DPO or other contact point —
   [`13-dpo-and-eu-representative.md`](13-dpo-and-eu-representative.md).
3. The likely consequences.
4. The measures taken or proposed, including, where appropriate, measures to mitigate possible
   adverse effects.

### To data subjects (art. 34(2)), in clear and plain language

Items 1, 2 and 4 above — the nature of the breach described plainly, the contact point, the likely
consequences, and the measures taken. Say what the person should do, if anything.

Art. 34(3) exempts individual communication where: the data was rendered unintelligible, for example
by encryption whose keys were not compromised; or subsequent measures ensure the high risk is no
longer likely to materialise; or individual communication would involve disproportionate effort — in
which case a **public communication** or equivalent measure is required instead. Relying on
encryption requires evidence about the keys, not an assumption. **[NEEDS-SIGNOFF]** per incident.

### From the operator to the tenant (first notice)

Send this without waiting for a complete picture: the awareness timestamp; what is known and what is
not; the tenants, corpora or stores possibly affected; whether content or only identifiers are
involved; the containment already applied; the next update time; and the operator's contact. Then
update on the stated schedule.

## 5. Per-incident record template

One file per incident, in the operator's evidence store.

```
Reference:              <BR-YYYY-NN>
Aware at (UTC):         <timestamp>   # the clock starts here
How we became aware:    <alert | report | audit | tenant | third party>
Category:               <confidentiality | integrity | availability>  (may be several)
Status:                 <open | contained | notified | closed>

Scope
  Tenants affected:     <count + identifiers>
  Subjects affected:    <count or best estimate, with the basis for the estimate>
  Data categories:      <categories; special categories yes/no>
  Records concerned:    <approximate number>
  Stores involved:      <per 10-erasure.md>
  Left the VPS:         <yes/no — and to where>

Cause
  Immediate cause:      <...>
  Contributing factors: <...>
  Evidence preserved:   <what, where, hash>

Risk assessment
  Likelihood:           <...>
  Severity:             <...>
  Reasoning:            <...>
  Conclusion:           <no risk | risk | high risk>
  Decided by / when:    <name / timestamp>

Notifications
  Tenant notified:      <timestamp, channel, by whom>
  Authority notified:   <timestamp, reference, or the recorded reason for not notifying>
  Subjects informed:    <timestamp, method, or the art. 34(3) exemption relied on>
  Phased updates:       <timestamps>

Remediation
  Containment:          <...>
  Fix:                  <...>
  Verification:         <how we know it worked>
  Follow-up items:      <tracked where>

Closed at:              <timestamp>   Closed by: <name>
Lessons applied:        <what changed so this cannot recur the same way>
```

A decision **not** to notify is itself a recorded decision, with its reasoning and its author. "We
concluded there was no risk" without a written assessment is indistinguishable, after the fact, from
not having looked.

## 6. Risk assessment guidance

Weigh: the type of breach; the nature, sensitivity and volume of the data; how easily individuals
can be identified; the severity of the consequences; special characteristics of the subjects
(vulnerable people, employees, patients); the number of subjects; and whether the data was
intelligible to whoever obtained it.

Two aggravating factors recur on this platform and should raise the assessment: document content is
of unknown composition, so a leak of "some documents" may be a leak of special categories; and a
cross-tenant leak breaches two controllers at once, both of whom must be notified.

Containment that destroys evidence makes the notification **larger**, because an unknowable scope
must be reported as the worst plausible scope. Preserve first.

## 7. Annual test

Art. 32 requires a process for regularly testing the effectiveness of measures. Rehearse this
procedure **once a year**, as a tabletop exercise against a realistic scenario, and record the
result.

| Date | Scenario | Participants | Time to first tenant notice | Time to draft authority notice | Gaps found | Actions |
|---|---|---|---|---|---|---|
| — | **never run** | — | — | — | — | — |

**[NEEDS-HOST]** and **[NEEDS-SIGNOFF]** — the rehearsal needs the real contacts and the real
notification channel to be meaningful. A rehearsal that stops at "we would email someone" has tested
nothing.

## 8. Related

- [`../runbooks/11-data-breach-response.md`](../runbooks/11-data-breach-response.md) — the procedure
  to execute.
- [`../runbooks/08-suspected-cross-tenant-leak.md`](../runbooks/08-suspected-cross-tenant-leak.md) ·
  [`../runbooks/09-log-leak-incident.md`](../runbooks/09-log-leak-incident.md) ·
  [`../runbooks/02-restore-from-backup.md`](../runbooks/02-restore-from-backup.md)
- [`13-dpo-and-eu-representative.md`](13-dpo-and-eu-representative.md) — the contact and the
  authority.
- [`03-art28-agreement-checklist.md`](03-art28-agreement-checklist.md) — the contractual
  notification clause.
- [`15-national-law.md`](15-national-law.md) — additional or shorter national duties.
- [`../spec-index.md`](../spec-index.md) — `08A-J`.
