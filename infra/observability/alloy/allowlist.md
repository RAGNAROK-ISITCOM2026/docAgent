# infra/observability/alloy/allowlist.md — the JSON log schema and the only permitted fields

> Status: **specified, never enforced against a running service.** No service emits a log line
> yet. The collector stage that enforces this exists (`config.alloy:31-75`); the emission side
> does not.
>
> **The data lives in [`../allowlist.json`](../allowlist.json).** That file is the single
> definition services import and reviewers diff. This file is the reasoning and the schema.
> If the two disagree, the JSON wins and this file is the defect.

## 1. The prohibition, first

Never log API keys, cookies, document content or excerpts, prompts, LLM responses, user
questions, filenames, or emails. **This is not disableable in production** — there is no debug
flag, no environment override, no "temporary" switch, and no support-case exception. A verbose
mode may add timing and identifiers, never content.

Two consequences people get wrong:

- **A filename is personal data here.** Reference documents by `document_id` and `version_id`.
  `invoice_Dupont_2024.pdf` names a person.
- **A resolved HTTP path is personal data.** `/api/v1/documents/7f3a.../pages/4` carries an id.
  Log the **route template** `/api/v1/documents/{document_id}/pages/{page}` instead. This is why
  `http.route` is allowlisted and the raw path is not.

## 2. Allowlist, not denylist — and why

The collector drops every attribute **not** named in the allowlist, rather than redacting
attributes known to be bad.

A denylist fails on the field nobody thought of. Add `upload_original_name` upstream and a
denylist ships it to Loki until someone notices; an allowlist withholds it from the first line.
The cost is real — a legitimate new field is invisible until the allowlist is updated — and it is
the right trade. **An invisible metric is an inconvenience; a leaked excerpt is a breach.**

## 3. The JSON log schema

One JSON object per line on stdout. No multi-line records, no free-text message field.

```json
{
  "ts": "2026-12-03T02:14:07.182Z",
  "severity": "info",
  "service": "api",
  "event": "document.accepted",
  "tenant_id": "t_01HQ...",
  "user_ref": "u_9f2c...",
  "correlation_id": "c_01HQ...",
  "job_id": "j_01HQ...",
  "run_id": null,
  "http.route": "/api/v1/documents",
  "http.status_code": 202,
  "status": "ok",
  "duration_ms": 41,
  "count": 1,
  "error_code": null
}
```

| Field | Required | Notes |
| --- | --- | --- |
| `ts` | yes | RFC 3339, UTC, millisecond precision |
| `severity` | yes | `debug` \| `info` \| `warn` \| `error` \| `fatal` |
| `service` | yes | bounded enum — see `allowlist.json` |
| `event` | yes | **enumerated code, never a sentence** |
| `tenant_id`, `correlation_id` | yes | every line, for audit and security only |
| `user_ref` | when an actor exists | pseudonym, never a user id or email |
| `job_id`, `run_id` | when in a job/run | null otherwise |
| everything else | optional | must appear in `allowlist.json` |

### Why `event` is a code and not a message

`"event": "document.accepted"` is greppable, countable, translatable and provably content-free.
`"message": "Accepted invoice_Dupont.pdf for tenant Acme"` is none of those. A free-text field is
where content leaks in practice, which is why **the collector drops the log body outright**
(`config.alloy:60-61`) rather than trusting it to stay clean.

Event codes are namespaced `<domain>.<outcome>`: `document.accepted`, `document.quarantined`,
`acl.refused`, `job.enqueued`, `queue.backpressure_active`, `erasure.verified`,
`provider.budget_refused`.

### Errors

`error_code` is a typed code from `packages/contracts` — never an exception message, never a
stack frame, never a bound SQL parameter. Stack traces are not emitted to telemetry at all; a
scrubbed trace is still a trace with locals in it.

## 4. Cardinality — the rule that keeps metrics affordable and private

Three classes, defined in `allowlist.json`:

| Class | Metric label? | Examples |
| --- | --- | --- |
| `bounded` | **yes** | `service`, `severity`, `status`, `queue`, `node`, `error_code`, `http.route`, `http.status_code`, `model` |
| `bounded_by_contract` | **exceptions only** | `tenant_id` |
| `unbounded` | **never** | `user_ref`, `job_id`, `run_id`, `correlation_id` |

**`correlation_id` as a metric label would create one time series per request.** That is an
outage on a 192 MB collector, and it is also a privacy problem: a per-request series is a
behavioural record of one person. Unbounded identifiers belong on logs and spans, where they are
needed for tracing, and nowhere else.

### `tenant_id` on metrics is restricted, deliberately

`tenant_id` grows with signed tenants — bounded, but not small, and it multiplies against every
other label. It is permitted on exactly four metrics (`metric_label_exceptions` in
`allowlist.json`), each supporting a per-tenant budget or quota decision that cannot be made from
an aggregate, and each limited to **`tenant_id` plus at most one other bounded label**.
`tenant_id × http.route` is forbidden: the product is unbounded in practice.

> **Known discrepancy, not yet fixed.** `config.alloy:69` currently allows `tenant_id` on *all*
> metrics. Narrowing it to the four exception metrics is required before the first service emits,
> and is tracked as an open item in `../README.md` §4. Reported rather than changed here: the
> collector config is a verified artifact and editing it belongs with the test that proves the
> narrowing.

## 5. Aggregation floor — no per-person metrics

User-activity and agentic metrics are **aggregated only, never per person** (spec 08A-I, 13). A
user-activity metric computed over fewer than **5** distinct subjects is not emitted: with a
population of one, an "aggregate" is that person's record.

No per-employee scoring, ranking or comparison, ever. Identifiers exist for security and audit —
never for evaluating people.

## 6. LLM spans — the exact permitted set

An LLM trace carries **identifiers, model, token count, duration, cost, error code. Nothing
else.** The exact list is `llm_span.permitted_attributes` in `allowlist.json`, enumerated
separately so a unit test can assert set equality rather than absence of a few known-bad keys.

The test must fail on any attribute outside the list, and specifically on any key matching
`/prompt|response|completion|message|content|text|question/i`. That test is a P1 item in
`../README.md` §4 and is **not written**.

## 7. Changing this allowlist

1. Edit [`../allowlist.json`](../allowlist.json) — the data — and this file's reasoning together.
2. State: the field name, why it is needed, **proof it cannot carry content**, and its
   cardinality class.
3. A field whose content-freedom cannot be proven is refused. Unknown sensitivity is treated as
   Sensitive.
4. Re-run the log-leak test ([`../tests/log_leak_test.md`](../tests/log_leak_test.md)).
5. The collector's `keep_keys` lists must be updated in the same change.

**A service cannot opt a field in on its own.** There is no code path by which a logger widens
the allowlist at runtime.

## 8. Not verified

- No service emits a log line, so the schema has never been produced.
- The allowlist has never been enforced against real telemetry.
- No drift check binds `config.alloy`'s three `keep_keys` lists to `allowlist.json`. **This is a
  file-level gap, not a host one**, and is tracked unticked in `../README.md` §4.
- `scripts/log-leak-test.sh:484` looks for a declared permitted-fields file; `allowlist.json` now
  exists, but the test's injection drivers remain unbound to `packages/contracts`, so the gate
  still cannot execute the scenario.

## 9. Related

- [`../allowlist.json`](../allowlist.json) — the single definition · [`redaction.md`](redaction.md) — the drop mechanics
- [`config.alloy`](config.alloy) — the enforcement point
- [`../tests/log_leak_test.md`](../tests/log_leak_test.md) — the test that proves it
- [`../README.md`](../README.md) §5 — the logging prohibition in full
- [`../../../packages/db/schema/retention.md`](../../../packages/db/schema/retention.md) — telemetry retention row
