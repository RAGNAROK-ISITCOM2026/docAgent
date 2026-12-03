# baseline — gate-log-leak

| field | value |
| --- | --- |
| metric | the log-leak gate's verdict: injected fake personal data must appear in no log or trace |
| gate | `scripts/log-leak-test.sh` |
| unit | verdict (`executed-and-passed` / `executed-and-failed` / `unverified-by-execution`) |
| direction | only `executed-and-passed` is a pass |
| **current value** | **`matcher verified; platform unverified by execution`** |
| measurement date | 2026-12-03 |
| recorded by | teammate H (wave 2) |

## What was run, and what it proves

```
bash scripts/log-leak-test.sh --self-test     # exit 0
```

```
log-leak-test.sh: self-test passed - 6 class(es) detected by field path,
log-leak-test.sh: in key position and nested, with no value echoed in any finding.
log-leak-test.sh: this proves the matcher, NOT the platform. The gate did not execute.
```

Six canary classes were detected by field path, in key position and nested, and **no finding
echoed the canary value** — which matters, because a leak detector that quotes the leak into its
own report is a second leak.

**The script says so itself and it is right: this proves the matcher, not the platform.** The
self-test feeds the matcher fabricated log lines. It establishes that the detector would catch a
leak; it establishes nothing about whether DocAgent emits one. Those are different claims and
this file keeps them apart.

## Why the platform half is unverified

The gate needs a running stack emitting real log lines with injected fake personal data. It was
not run against one. That is **`unverified by execution`** — which is neither "passes" nor
"fails", and must not be written up as either.

## The transport suite covers part of the same ground, differently

`services/api/tests/transport/test_middleware_order.py::test_no_log_line_from_a_request_carries_personal_data`
drives real HTTP requests through the mounted app — an upload with a filename, a job with a
subject question — and asserts that `CANARY-FILENAME`, `CANARY-QUESTION` and `CANARY-CONTENT`
appear in no captured log record, and that the field names `filename`, `original_filename`,
`subject`, `email` and `prompt` appear in no emitted line. 988 tests pass, including that one.

That is real evidence about the API's own log lines, and it is **narrower than the gate**: it
covers one deployment unit, in-process, over the requests the suite happens to make. It does not
cover the workers, the edge, the broker, traces, or anything written by a real driver. It reduces
the risk; it does not close the gate.

## What would make this `executed-and-passed`

A target environment with the stack running, fake personal data injected through a real request
path, and the gate pointed at the collected logs and traces of every deployment unit — `web`,
`edge-auth`, `api`, `worker-ocr`, `worker-agent` — not only the API.
