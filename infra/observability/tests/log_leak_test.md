# infra/observability/tests/log_leak_test.md — inject fake personal data, fail if it surfaces

> Status: **harness written, scenario not executable.** `scripts/log-leak-test.sh` (579 lines)
> implements the gate, the canary classes, the sink catalogue and the fail-closed reporting. Its
> **injection drivers are deliberately unbound** (`:544-555`): *"Deliberately not implemented
> against a guessed contract: packages/contracts is the single source of truth."* So the gate
> runs, finds it cannot drive the pipeline, and records `skip` — **never `pass`**.
>
> This file is the specification the script implements. It is the *why*; the script is the *how*.
> Unit-level coverage of the same rule lives in
> `services/api/tests/security/test_log_allowlist.py`.

## 1. What this test proves, and why a review cannot

Code review proves that the lines *you read* carry no personal data. This test proves that the
lines *the system actually emits* carry none — including from a dependency nobody reviewed, a
framework's default access log, an error path taken once a month, and a library that helpfully
interpolates a filename into a message.

It is a **release gate**, not a nice-to-have, because the logging prohibition is not disableable
in production and an undetectable violation is indistinguishable from compliance.

## 2. The canary classes

Six classes, from `log-leak-test.sh:28-34`. Values are **generated at run time** and every one
embeds the run marker, so a hit is always attributable to *this* run — a stale line from a
previous run can neither pass nor fail the gate.

| Class | Field role | Injected at |
| --- | --- | --- |
| `person_name` | subject full name, Latin script | body, upload meta, subject |
| `person_name_ar` | subject full name, Arabic script | body, run subject |
| `email` | subject email address | body, upload meta, export |
| `iban` | IBAN shape, checksum deliberately invalid | body |
| `filename` | uploaded file name | multipart filename, export |
| `question` | end-user question text | run subject, QA request |

**Arabic script is a separate class on purpose.** A redaction rule written against Latin-script
patterns passes a Latin test and leaks Modern Standard Arabic. The platform's target corpus is
French / MSA / bilingual, so the test corpus is too.

**The IBAN has an invalid checksum** so the fixture can never be mistaken for a real account.

**`filename` is a canary class at all** because filenames are personal data here —
`invoice_Dupont_2024.pdf` names a person. This is the class most likely to leak, because every
upload framework logs it by default.

## 3. Transforms — a canary that is encoded is still a leak

Each class is searched for in multiple encodings (`raw,lower,url,jsonu,b64`):

| Transform | Why |
| --- | --- |
| `raw` | the obvious case |
| `lower` | a logger that normalises case |
| `url` | percent-encoding in a query string or a trace attribute |
| `jsonu` | `\uXXXX` escapes — how JSON serialisers emit non-ASCII, which is the **normal** encoding for the Arabic canary |
| `b64` | base64 in a payload dump or an error envelope |

A test that searches only for the raw string reports clean while the Arabic name sits in the log
as `محمد`. That is the specific failure this list exists to prevent.

## 4. Injection path — the full journey

The canaries are driven through **upload → OCR → agent run → export**, because each stage has a
different leak surface:

| Stage | Why it is a distinct risk |
| --- | --- |
| Upload | multipart filename, content-type sniffing, antivirus handoff |
| OCR | the one stage that *reads the content*; per-page errors are where excerpts surface |
| Agent run | prompts, LLM responses, tool arguments, graph node state |
| Export | rendered output, manifest, download link, export filename |

Testing only upload would miss the three stages that handle content.

## 5. Sinks scanned — and the rule that makes the result trustworthy

Container stdout per unit, the collector's output, the log store, traces, and **metric labels**.

Two properties from `log-leak-test.sh`:

- **Lines are pulled and matched locally** (`:39-41`). Canaries are *never* sent to a query engine
  as a search term — otherwise the probe would plant the token it is looking for, and the query
  log itself becomes the leak.
- **Metric labels are scanned, not just logs.** A canary in a metric label is both a leak and a
  cardinality explosion. `allowlist.json` forbids unbounded labels precisely here.

## 6. Fail-closed semantics — the whole value of the gate

From `log-leak-test.sh:120-122`: *"There is no `--skip`, no `--allow`, no `--soft-fail` and no
environment variable that relaxes this gate. A gate that did not execute can never exit 0."*

| Situation | Result |
| --- | --- |
| Canary found in any sink, any transform | **FAIL** |
| A sink could not be read (tool missing, endpoint down, var unset) | **`skip`** — recorded, never `pass` |
| A canary was generated but never injected | **`skip`** — *"no pipeline stage was driven"* |
| `PRIVACY_LOG_REDACTION` cannot be confirmed | **`skip`** — a target that *disables* it **fails** |
| The permitted-fields file is absent | **`skip`** — *"the permitted log fields are declared nowhere"* |
| Every item enumerated but no verdict produced | **`skip`** — *"the gate never reached this item"* |

`skip` is not a pass and must not be aggregated into one. An unverifiable sink is an
**unmeasured** sink.

> **Resolved this pass:** the permitted-fields check (`:484`) previously had nothing to read.
> [`../allowlist.json`](../allowlist.json) now exists, so that specific `skip` should clear.

## 7. What is reported

Per sink: sink id, class id, transform, verdict, and — on failure — the **line number and the
sink**, never the matched value.

**The matched value is withheld on purpose.** A test that prints the canary it found writes
personal-data-shaped content into CI logs, which are a sink nobody scans. The same discipline
appears in `seed-synthetic.sh` ("the values are withheld on purpose") and in the erasure replay
("counts only, because the only acceptable count is zero").

## 8. When it runs

- **CI, on every change** — a P0 item in `../README.md` §4, **not yet wired** to any workflow.
- **Before every release**, as a gate.
- **After any change** to `allowlist.json`, `config.alloy`, or a service's logger.
- **During a log-leak incident**, per
  [`../../../docs/runbooks/09-log-leak-incident.md`](../../../docs/runbooks/09-log-leak-incident.md).

It **mutates the target** (it uploads a synthetic document), so it never runs against production
without the explicit acknowledgement flag, and it never writes to this repository.

## 9. Not verified

- The scenario has **never executed**: injection drivers are unbound to `packages/contracts`.
- No service emits a log line, so there is nothing to scan yet.
- The test is **not wired into any workflow** — `scripts/log-leak-test.sh` appears in no file
  under `.github/workflows/`.
- No allowlist-drop test exists on the collector config (DoD item, `../README.md` §6).

## 10. Related

- `scripts/log-leak-test.sh` — the implementation
- `services/api/tests/security/test_log_allowlist.py` — unit-level coverage of the same rule
- [`../allowlist.json`](../allowlist.json) · [`../alloy/allowlist.md`](../alloy/allowlist.md) · [`../alloy/redaction.md`](../alloy/redaction.md)
- [`../README.md`](../README.md) §5 — the logging prohibition in full
- [`../../../docs/runbooks/09-log-leak-incident.md`](../../../docs/runbooks/09-log-leak-incident.md)
