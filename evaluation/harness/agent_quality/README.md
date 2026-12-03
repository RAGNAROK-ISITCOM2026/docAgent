# harness/agent_quality — Did the run finish, how hard did it try, and what did the broker refuse?

> Deployment unit: n-a (developer and CI tooling; never in the request path, never tenant data)
> Spec sections: 13 (metrics), 04/05 (agents), 02 (Tool Broker), 08A (privacy)
> Phase: P1 metric family. The suite exists; **no agent run has been scored** — see §4.

## 1. Responsibility

One suite, four questions, answered per workflow and per document type — **always in aggregate**:

1. Did the run finish? — **success / failure / timeout / abandoned / rejected** rates.
2. How hard did it try? — **retry rate**, **retries per run**, **max retries observed**, and the
   duration p50/p95/p99.
3. What did the Tool Broker refuse, and why? — **tool-call rejection rate** over *calls*, broken
   out by reason code.
4. How often did a reviewer change the outcome? — **human override rate**, over runs that actually
   reached a reviewer.

**Owns**
- The agent trace input contract and its refusals.
- The outcome, retry, timeout, broker-rejection and override quantities.
- The minimum-population rule that keeps a thin slice from being published as a percentage.

**Does not own**
- Goal accuracy, tool-call *correctness* and route accuracy — not implemented; they need labelled
  expected behaviour, which does not exist yet.
- Whether the broker's decision was *right* — that is the allowlist and the injection-inertness
  gate, not a rate.
- Metric definitions — `../../README.md`, `../../metrics/agentic.md`.
- Baselines and the CI verdict — `../../baselines/`, `../gates/`.

## 2. Planned structure

```
evaluation/harness/agent_quality/
  README.md        # this file
  __init__.py
  run.py           # run() -> result record; render / --json / --min-success-rate
```

## 3. Interfaces & contracts

**Inbound — recorded traces** (`--runs`, one JSON object per terminal run):

| field | required | meaning |
| --- | --- | --- |
| `run_id` | yes | audit identifier; the only id that reaches the record is a count |
| `workflow` | yes | breakdown axis |
| `status` | yes | `success` \| `failure` \| `timeout` \| `abandoned` \| `rejected` — anything else is an error |
| `tenant_id` | no | **counted, never listed** in the output |
| `document_type` | no | enum-like label; defaults to `unspecified` |
| `retries` | no | number of retries; defaults to 0 |
| `timed_out` | no | defaults to `status == "timeout"` |
| `duration_ms` | no | wall clock; absent means that run is out of the quantiles |
| `error_code` | no | a **code**, never a message |
| `tool_calls[]` | no | `{tool, verdict, reason}`; `verdict != "allowed"` counts as a rejection |
| `human_review_required` | no | whether policy sent this run to a reviewer |
| `human_override` | no | the reviewer's decision; absent while review is pending |

**The loader refuses the record outright** if it carries `user_id`, `user`, `actor`, `operator`,
`reviewer_id`, `email`, `prompt`, `response`, `llm_response`, `question`, `document_text` or
`filename`. This is not a filter — it is an `InputError`, because a trace that can be sliced by
person is the beginning of a performance score on a person, and this platform does not produce
one. Unknown fields are ignored and never emitted.

**Outbound — the result record** (`--json`):

```
suite                   agent-quality
config                  {min_population, config_hash}
inputs_present          false -> every metric is the literal "unmeasured"
coverage                run_records, tenants_seen (a count), workflows_seen, statuses_seen
overall                 the block below
per_workflow            the same block per workflow
per_document_type       the same block per document type
status_counts           {status -> count}
error_codes             {code -> count}
tool_rejection_reasons  {reason -> count}
```

Block: `n`, `success_rate`, `failure_rate`, `timeout_rate`, `retry_rate`, `retries_per_run`,
`max_retries_observed`, `tool_calls`, `tool_call_rejection_rate`,
`runs_with_a_rejected_tool_call`, `runs_requiring_review`, `runs_reviewed`,
`human_override_rate`, `duration_ms` (p50/p95/p99).

There is no `--dataset`: traces are observational, not a labelled corpus. The corpus rule still
applies — see §5.

Exit codes: `0` measured · `1` `--min-success-rate` breached, **including when the rate is
`unmeasured`** · `2` nothing measured · `3` input invalid.

**Events** — none.

### What each number means, and what it does not

| Measured | Definition | Must NOT be read as |
| --- | --- | --- |
| `success_rate` | runs with status `success` / runs | output quality, or a score on a person |
| `failure_rate` | `failure` + `abandoned` + `rejected` / runs | the same thing as `timeout_rate` |
| `retry_rate` | runs with ≥ 1 retry / runs | how many retries it took — that is `retries_per_run` |
| `tool_call_rejection_rate` | rejected calls / **calls** | a defect rate — see below |
| `human_override_rate` | overridden / runs that reached a reviewer | reviewer performance, or a reason to drop review |
| `duration_ms` p99 | nearest-rank quantile of recorded durations | VPS capacity — that is the capacity model |

**A rejected tool call is the Tool Broker working.** Refusing a call outside the allowlist, with a
bad schema, or past its timeout is the designed behaviour. Driving this rate to zero by widening
the allowlist would be a security regression that looks like an improvement, which is why the rate
is always published broken down by reason code and why `../../baselines/agent-tool-call-rejection-rate.md`
sets **no** target.

## 4. Implementation plan

- [x] Trace contract, with hard refusal of per-person identifiers and content fields.
- [x] Outcome, retry, timeout rates; duration quantiles; status and error-code counts.
- [x] Broker rejection rate over calls, broken out by reason.
- [x] Override rate scoped to runs that reached a reviewer; pending review excluded, not counted
      as "not overridden".
- [x] `--min-population` (default 10) suppressing any thin slice; counts never suppressed.
- [x] `unmeasured` on absent inputs; a suppressed rate fails a gate rather than passing it.
- [x] `--json`, `--out`, `--min-success-rate`.
- [ ] Score real traces and record baselines in `../../baselines/agent-*.md`.
- [ ] Goal accuracy, tool-call accuracy and route accuracy, once expected behaviour is labelled.
- [ ] Fallback events: an unauthorised provider fallback must fail the suite, not be a datapoint.
- [ ] Cost and token budget per run, once traces carry them.
- [ ] Wire into CI once `../gates/` exists.

### Measured — the harness arithmetic, not agent quality

Run on 2026-12-02, CPython 3.12.15, `config_hash eb0394917f9a705e` (with `--min-population 1`),
against `../tests/fixtures/agent_runs_synthetic.jsonl` — **12 fabricated traces** written by hand
to exercise every branch:

```
.venv/bin/python evaluation/harness/agent_quality/run.py \
  --runs evaluation/harness/tests/fixtures/agent_runs_synthetic.jsonl --min-population 1
```

| quantity | value |
| --- | --- |
| `n` | 12 |
| `success_rate` / `failure_rate` / `timeout_rate` | 0.6667 / 0.2500 / 0.0833 |
| `retry_rate` / `retries_per_run` / `max_retries_observed` | 0.4167 / 0.6667 / 3 |
| `tool_calls` / `tool_call_rejection_rate` | 14 / 0.2857 |
| rejection reasons | `acl_denied` 1, `broker_timeout` 1, `not_allowlisted` 1, `schema_invalid` 1 |
| `runs_requiring_review` / `runs_reviewed` / `human_override_rate` | 8 / 8 / 0.2500 |
| `duration_ms` p50 / p95 / p99 | 7300 / 15100 / 60000 |

At the **default** `--min-population 10`, the same run publishes the overall block and reports
every `per_workflow` and `per_document_type` rate as `unmeasured`, because no slice reaches 10
runs. That is the rule working, and it is asserted by a test.

**These figures describe the fixture file, not any agent.** No baseline is derived from them.

### Unmeasured — do not infer these

- **Agent quality of anything.** No real trace has been scored; every agent baseline reads
  `unmeasured`.
- **Goal accuracy, tool-call accuracy, route accuracy.** Not implemented. A high success rate is
  compatible with a wrong answer and a wrong route.
- **Whether a broker rejection was correct.** This suite counts rejections; it does not judge them.
  Injection inertness is a pytest gate, not a rate.
- **Cost and tokens.** Not in the trace contract yet.
- **Capacity.** Durations here are a fixture's numbers, not measurements on the 8 GB / 4 vCPU host.
- **Anything per person.** By construction. The suite has no notion of a named individual.
- **Human review.** A low override rate is not evidence that review can be skipped.

## 5. Rules & constraints

- **Aggregates only, with a publication threshold.** `--min-population` (default 10) suppresses
  any slice below the threshold to `unmeasured`. Counts are still published, so a thin slice is
  visible as thin rather than hidden.
- **No per-person identifier, ever.** Refused at load time with an error naming the field.
- **`tenant_id` is counted, not listed.** Tenant ids are audit identifiers and do not belong in a
  metric feed; `coverage.tenants_seen` is a number.
- **Codes, not messages.** `error_code` is an enum-like code; the privacy guard rejects anything
  sentence-shaped, so a stray message breaks the run instead of being published.
- **An unknown status is an error**, not an "other" bucket. A silent bucket is how a new failure
  mode disappears.
- **A suppressed rate fails a gate.** `--min-success-rate` treats `unmeasured` as a failure: a
  gate that cannot be evaluated must not pass.
- **Corpus rule.** Traces must come from a dedicated evaluation tenant or be synthetic. No real
  tenant's run, prompt or feedback without that tenant's written instruction and a legal basis.
- **Deterministic and offline.** Standard library only. Budget: < 1 s, < 100 MB RSS, zero cost.

## 6. Definition of Done

- [x] Input and output contract documented and versioned here.
- [x] Unit, edge-case, privacy and refusal tests (`../tests/test_agent_quality.py`).
- [x] No personal data, prompt or message in the output; asserted by test.
- [x] Time and memory budget stated.
- [x] Acceptance evidence recorded above with the exact command and config hash.
- [x] Operator documentation: §3 exit codes; the suite writes only to `--out`.
- [x] No new store.
- [x] Aggregation threshold implemented and tested, so no metric can describe an individual.
- [ ] Baselines recorded — blocked on there being a real trace to score.
- [ ] CI gate wired — blocked on `../gates/`.

## 7. Related

- [../README.md](../README.md) — the runner, gates, budgets, reproducibility rule
- [../common/README.md](../common/README.md) — loading, arithmetic, the privacy guard
- [../../baselines/](../../baselines/) — `agent-run-success-rate`, `agent-retry-rate`,
  `agent-timeout-rate`, `agent-tool-call-rejection-rate`, `agent-human-override-rate`
- [../../README.md](../../README.md) — the four metric families; agentic metrics are aggregated,
  never per person
- `services/worker-agent/tests/` — the inter-tenant, log-leak and injection-inertness gates, which
  are pytest suites and not part of this harness
