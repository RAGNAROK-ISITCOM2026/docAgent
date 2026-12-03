# NNNN - <the decision in one line, active voice>
Status: proposed
Date: YYYY-MM-DD
Deciders: <roles only — never a personal name>
Spec sections: <00..14, and 08A letters where they apply>
Phase: <P0 | P1 | P2 | P3>

<!--
Copy this file to NNNN-short-kebab-case-title.md. NNNN is zero-padded, four digits, allocated in
merge order, never reused and never renumbered. The kebab-case part of the filename must match the
H1 above. Delete these comments.

Lifecycle: proposed -> accepted | rejected; an accepted ADR may later become superseded.
An accepted ADR is NOT edited in place. A changed mind produces a new ADR and the old file keeps
its text, with its Status changed to `superseded by NNNN` and a link forward.

A decision that is still open is itself recorded — as a `proposed` ADR whose Decision section says
what is deferred and whose `### Gate` names the measurement that would settle it. "We have not
decided yet" is a record, not an absence of one.

Rules this file must respect:
- No credentials, endpoints, tenant identities or personal data. Environment variable NAMES only.
- No claim that DocAgent is GDPR-compliant, and no claim that anything is deployed. The repository
  distinguishes *specified*, *implemented* and *deployed*; say which one applies.
- Never record a bypass of a security or privacy control. Record the constraint instead.
- Every relative link must resolve to a path that exists.
-->

## Context

The forces that made this decision necessary, with numbers where numbers exist: the VPS envelope
(8 GB RAM, 4 vCPU, 0 GPU, >= 1 GB system RAM kept free), GDPR obligations, component licences,
team size, and anything already measured. State what the French design source
([`../../docagent.html`](../../docagent.html)) already settles and what it leaves open.

Separate *specified* from *implemented* from *deployed*. A sentence that cannot be attributed to
one of the three does not belong here.

## Decision

One sentence, active voice. For a deferred decision, say what is deferred and add:

### Gate

The measurement, benchmark, contract or control that would settle it — specific enough that
someone else could run it and get an answer.

## Options rejected

- **<Option>** — why it lost.
- **<Option>** — why it lost.

Name the option even when it was obviously wrong: an unnamed option returns in six months.

## Consequences

What becomes easier, what becomes harder, and what must now be watched — each with the metric,
test or runbook that watches it.

## Compliance impact

Retention, erasure, sub-processors, international transfers, DPIA screening. If the decision adds
a store, that store must appear in the retention and erasure tables in the same change
([`../../services/api/app/privacy/retention.py`](../../services/api/app/privacy/retention.py),
[`../../packages/db/schema/retention.md`](../../packages/db/schema/retention.md),
[`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md)). If it moves data off the VPS, say so
explicitly. If there is no impact, write "None" and say why.

## Verification

The test, benchmark or runbook that will show this decision still holds — a path, not a promise.

## Related

- [`README.md`](README.md) — the ADR rules and lifecycle
- [`index.md`](index.md) — the decision index
