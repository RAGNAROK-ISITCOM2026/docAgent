# logging — JSON logging with a field allowlist, then redaction

> Deployment unit: api
> Spec sections: 08A, 10
> Phase: P0

## 1. Responsibility

The mechanism behind "nothing personal reaches a log line". `allowlist.py` names the only fields
that may be emitted; `redaction.py` scrubs the values that passed; `config.py` builds the record
and the single stdout handler. Order is allowlist first, redaction second: the allowlist is the
guarantee, redaction is the net.

**Owns**
- `LOG_FIELD_ALLOWLIST` and `FORBIDDEN_FIELD_NAMES`, and the drop (never truncate) rule.
- The redaction patterns for keys, tokens, cookies, emails, DSNs, filenames and id-like numbers.
- `log_line()` (pure, returns the record) and `StructuredLogger` (satisfies `LoggerPort`).

**Does not own**
- What a module chooses to log — each module decides, but only from the allowlist.
- Tracing attributes — `../tracing` mirrors this allowlist when it lands.

## 2. Planned structure

```
logging/
  allowlist.py   # the only permitted field names; everything else is dropped
  redaction.py   # pattern-based scrubbing of the values that passed
  config.py      # log_line(), configure_logging(), StructuredLogger
```

## 3. Interfaces & contracts

`log_line(event, level, **fields) -> dict` is pure and is what the tests assert on.
`StructuredLogger.info/warn/error/security`; `security` is never sampled. Every record carries
`timestamp`, `level`, `event` and a `correlation_id`, plus `dropped_count` when a field was refused.

## 4. Implementation plan

### P0
- [x] Allowlist with a drop-not-truncate rule and a non-scalar guard
- [x] Redaction applied after the allowlist, not disableable
- [x] Context fields attached automatically from the contextvar
- [ ] Deterministic sampling that never drops warnings, errors or security events
      *(implemented in `config.py:98,104-109`; `StructuredLogger` is instantiated by no test at all,
      so neither the determinism nor the never-sample rule for `SECURITY_EVENTS` is asserted.)*
- [ ] Span attribute allowlist mirroring this one (with `../tracing`)

## 5. Rules & constraints

- A field name not in `LOG_FIELD_ALLOWLIST` is dropped; only the count is reported, never the name.
- Adding a field is a reviewed decision: identifiers, counts, durations, codes and booleans only.
- `user_id` is pseudonymous by construction — `core/identity` refuses an email as a principal.

## 6. Definition of Done

- [x] 67 assertions in `tests/security/test_log_allowlist.py`, including one per forbidden name
- [x] The allowlist and forbidden-name sets are asserted disjoint, so a careless edit fails the build
- [ ] Trace-side leak test once OpenTelemetry is wired

## 7. Related

- [`../README.md`](../README.md) · [`../../privacy/README.md`](../../privacy/README.md)
- Spec: 10 (logs, metrics, traces), 08A (what must never be logged)
