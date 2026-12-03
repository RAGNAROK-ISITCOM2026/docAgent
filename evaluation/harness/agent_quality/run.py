"""Measure agent run outcomes from recorded run traces. Standard library only.

    .venv/bin/python evaluation/harness/agent_quality/run.py \
        --runs <traces>.jsonl [--json] [--min-population 10] [--min-success-rate 0.9]

Every figure here is an aggregate. The input contract *refuses* a trace carrying a per-person
identifier, because an agent metric that can be sliced by person is a performance score on a
person, which this platform does not produce. ``--min-population`` suppresses any group thinner
than the threshold, so a two-run slice cannot be published as a percentage.

A tool-call rejection by the Tool Broker is not an error to be minimised: refusing a call outside
the allowlist is the broker working. The rate is reported by reason so the two can be told apart.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, NamedTuple

# evaluation/harness is not an installed package: make `common` importable whether this file is
# run as a script or imported by the test suite.
_HARNESS_ROOT = str(Path(__file__).resolve().parents[1])
if _HARNESS_ROOT not in sys.path:
    sys.path.insert(0, _HARNESS_ROOT)

from common.privacy import assert_no_free_text
from common.records import UNMEASURED, InputError, load_jsonl, mean, quantiles, rate

SUITE_ID = "agent-quality"
DEFAULT_MIN_POPULATION = 10
DURATION_PROBES = (0.5, 0.95, 0.99)

TERMINAL_STATUSES = ("success", "failure", "timeout", "abandoned", "rejected")
REJECTION_VERDICTS = ("allowed", "rejected")

_RUN_KEYS = ("run_id", "workflow", "status")
# An agent trace identifies a tenant and a run, never a person. Rejected loudly, not dropped.
_FORBIDDEN_KEYS = (
    "user_id",
    "user",
    "actor",
    "operator",
    "reviewer_id",
    "email",
    "prompt",
    "response",
    "llm_response",
    "question",
    "document_text",
    "filename",
)


class Run(NamedTuple):
    run_id: str
    tenant_id: str
    workflow: str
    document_type: str
    status: str
    retries: int
    timed_out: bool
    duration_ms: float | None
    error_code: str
    tool_calls: int
    tool_rejections: int
    rejection_reasons: tuple[str, ...]
    review_required: bool
    override: bool | None


def _score_run(record: dict[str, Any]) -> Run:
    status = str(record["status"])
    if status not in TERMINAL_STATUSES:
        raise InputError(
            f"run {record['run_id']}: status {status!r} is not one of {list(TERMINAL_STATUSES)}"
        )
    calls = record.get("tool_calls") or []
    if not isinstance(calls, list):
        raise InputError(f"run {record['run_id']}: tool_calls must be a list")
    rejections = []
    for call in calls:
        if not isinstance(call, dict) or "verdict" not in call:
            raise InputError(f"run {record['run_id']}: each tool_call needs a verdict")
        if str(call["verdict"]) != "allowed":
            rejections.append(str(call.get("reason", "unspecified")))

    review_required = bool(record.get("human_review_required", False))
    override = record.get("human_override")
    duration = record.get("duration_ms")
    return Run(
        run_id=str(record["run_id"]),
        tenant_id=str(record.get("tenant_id", "unspecified")),
        workflow=str(record["workflow"]),
        document_type=str(record.get("document_type", "unspecified")),
        status=status,
        retries=int(record.get("retries", 0)),
        timed_out=bool(record.get("timed_out", status == "timeout")),
        duration_ms=None if duration is None else float(duration),
        error_code=str(record.get("error_code", "none")),
        tool_calls=len(calls),
        tool_rejections=len(rejections),
        rejection_reasons=tuple(rejections),
        review_required=review_required,
        # Only a run that actually reached a reviewer can be overridden.
        override=None if not review_required or override is None else bool(override),
    )


def _block(runs: list[Run], *, min_population: int) -> dict[str, Any]:
    reviewed = [r for r in runs if r.override is not None]
    retried = [r for r in runs if r.retries > 0]
    return {
        "n": len(runs),
        "success_rate": rate(
            sum(r.status == "success" for r in runs),
            len(runs),
            min_population=min_population,
        ),
        "failure_rate": rate(
            sum(r.status in ("failure", "abandoned", "rejected") for r in runs),
            len(runs),
            min_population=min_population,
        ),
        "timeout_rate": rate(
            sum(r.timed_out for r in runs), len(runs), min_population=min_population
        ),
        # Two different questions: how often a run retried at all, and how many retries it took.
        "retry_rate": rate(len(retried), len(runs), min_population=min_population),
        "retries_per_run": mean(
            [float(r.retries) for r in runs], min_population=min_population
        ),
        "max_retries_observed": max((r.retries for r in runs), default=0),
        "tool_calls": sum(r.tool_calls for r in runs),
        "tool_call_rejection_rate": rate(
            sum(r.tool_rejections for r in runs),
            sum(r.tool_calls for r in runs),
            min_population=min_population,
        ),
        "runs_with_a_rejected_tool_call": sum(bool(r.tool_rejections) for r in runs),
        "runs_requiring_review": sum(r.review_required for r in runs),
        "runs_reviewed": len(reviewed),
        "human_override_rate": rate(
            sum(bool(r.override) for r in reviewed),
            len(reviewed),
            min_population=min_population,
        ),
        "duration_ms": quantiles(
            [r.duration_ms for r in runs if r.duration_ms is not None], DURATION_PROBES
        ),
    }


def config_hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=True).encode("utf-8")
    ).hexdigest()[:16]


def run(
    *,
    runs_path: Path | None = None,
    min_population: int = DEFAULT_MIN_POPULATION,
) -> dict[str, Any]:
    """Score recorded agent traces. Returns the result record; raises only on invalid input."""
    record: dict[str, Any] = {
        "suite": SUITE_ID,
        "config": {"min_population": min_population, "config_hash": UNMEASURED},
        "inputs_present": False,
        "coverage": {
            "run_records": 0,
            "tenants_seen": 0,
            "workflows_seen": [],
            "statuses_seen": [],
        },
        "overall": _block([], min_population=1),
        "per_workflow": {},
        "per_document_type": {},
        "status_counts": {},
        "error_codes": {},
        "tool_rejection_reasons": {},
    }
    if runs_path is None or not runs_path.is_file():
        return record

    raw = load_jsonl(runs_path, required_keys=_RUN_KEYS, forbidden_keys=_FORBIDDEN_KEYS)
    runs = [_score_run(item) for item in raw]
    if not runs:
        return record

    record["inputs_present"] = True
    record["config"]["config_hash"] = config_hash(
        {"run_ids": sorted(r.run_id for r in runs), "min_population": min_population}
    )
    record["coverage"] = {
        "run_records": len(runs),
        # A count, not a list: tenant ids are audit identifiers and do not belong in a metric feed.
        "tenants_seen": len({r.tenant_id for r in runs}),
        "workflows_seen": sorted({r.workflow for r in runs}),
        "statuses_seen": sorted({r.status for r in runs}),
    }

    by_workflow: dict[str, list[Run]] = {}
    by_type: dict[str, list[Run]] = {}
    for item in runs:
        by_workflow.setdefault(item.workflow, []).append(item)
        by_type.setdefault(item.document_type, []).append(item)

    record["overall"] = _block(runs, min_population=min_population)
    record["per_workflow"] = {
        name: _block(group, min_population=min_population)
        for name, group in sorted(by_workflow.items())
    }
    record["per_document_type"] = {
        name: _block(group, min_population=min_population)
        for name, group in sorted(by_type.items())
    }
    record["status_counts"] = dict(sorted(Counter(r.status for r in runs).items()))
    record["error_codes"] = dict(
        sorted(Counter(r.error_code for r in runs if r.error_code != "none").items())
    )
    record["tool_rejection_reasons"] = dict(
        sorted(Counter(reason for r in runs for reason in r.rejection_reasons).items())
    )
    assert_no_free_text(record)
    return record


def _fmt(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:>9.4f}"
    if isinstance(value, int) and not isinstance(value, bool):
        return f"{value:>9d}"
    return f"{value!s:>9}"


def render(record: dict[str, Any]) -> str:
    lines = [
        f"suite              {record['suite']}",
        f"config hash        {record['config']['config_hash']}",
        f"min population     {record['config']['min_population']}",
        f"inputs present     {record['inputs_present']}",
        "",
        "coverage",
        f"  run_records             {record['coverage']['run_records']}",
        f"  tenants_seen            {record['coverage']['tenants_seen']}",
        f"  workflows_seen          {','.join(record['coverage']['workflows_seen']) or '-'}",
        f"  statuses_seen           {','.join(record['coverage']['statuses_seen']) or '-'}",
    ]

    def block(name: str, data: dict[str, Any]) -> list[str]:
        return [
            (
                f"  {name:<16} n={data['n']:<4} "
                f"ok={_fmt(data['success_rate'])} fail={_fmt(data['failure_rate'])} "
                f"timeout={_fmt(data['timeout_rate'])} retry={_fmt(data['retry_rate'])} "
                f"override={_fmt(data['human_override_rate'])}"
            )
        ]

    lines += ["", "overall"] + block("all", record["overall"])
    sections = (
        ("per workflow", "per_workflow"),
        ("per document type", "per_document_type"),
    )
    for title, key in sections:
        lines += ["", title]
        for name, data in record[key].items():
            lines += block(name, data)
        if not record[key]:
            lines.append("  unmeasured")

    overall = record["overall"]
    lines += [
        "",
        "tool broker",
        f"  tool_calls              {overall['tool_calls']}",
        f"  rejection_rate          {_fmt(overall['tool_call_rejection_rate'])}",
        "  rejection reasons (a rejection outside the allowlist is the broker working)",
    ]
    lines += [
        f"    {reason:<32}{count}"
        for reason, count in record["tool_rejection_reasons"].items()
    ] or ["    none"]
    lines += [
        "",
        "human review",
        f"  runs_requiring_review   {overall['runs_requiring_review']}",
        f"  runs_reviewed           {overall['runs_reviewed']}",
        f"  override_rate           {_fmt(overall['human_override_rate'])}",
        "",
        "run duration (ms)",
    ]
    lines += [
        f"  {probe:<24}{_fmt(value)}" for probe, value in overall["duration_ms"].items()
    ]
    lines += ["", "status counts"]
    lines += [
        f"  {status:<24}{count}" for status, count in record["status_counts"].items()
    ] or ["  none"]
    lines += ["", "error codes"]
    lines += [
        f"  {code:<24}{count}" for code, count in record["error_codes"].items()
    ] or ["  none"]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Agent quality suite.")
    parser.add_argument("--runs", type=Path, help="JSONL of recorded agent run traces")
    parser.add_argument(
        "--json", action="store_true", help="print the result record on stdout"
    )
    parser.add_argument(
        "--out", type=Path, help="also write the result record to this file"
    )
    parser.add_argument(
        "--min-population",
        type=int,
        default=DEFAULT_MIN_POPULATION,
        help="groups smaller than this report unmeasured instead of a number",
    )
    parser.add_argument(
        "--min-success-rate",
        type=float,
        default=None,
        help="exit 1 when the overall success rate is below this fraction",
    )
    args = parser.parse_args(argv)

    try:
        record = run(runs_path=args.runs, min_population=args.min_population)
    except InputError as error:
        print(f"{SUITE_ID}: INVALID INPUT - {error}", file=sys.stderr)
        return 3

    print(
        json.dumps(record, indent=2, ensure_ascii=False)
        if args.json
        else render(record)
    )
    if args.out:
        args.out.write_text(
            json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    if not record["inputs_present"]:
        print(f"{SUITE_ID}: NOTHING MEASURED - inputs absent", file=sys.stderr)
        return 2
    if args.min_success_rate is not None:
        success = record["overall"]["success_rate"]
        if success == UNMEASURED or success < args.min_success_rate:
            print(
                f"{SUITE_ID}: FAIL success_rate {success} < {args.min_success_rate}",
                file=sys.stderr,
            )
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
