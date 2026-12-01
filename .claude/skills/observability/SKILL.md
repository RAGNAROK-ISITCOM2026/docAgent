---
name: observability
description: What to log, measure and trace in DocAgent — and the content that must never appear in a log or trace. Use when adding logging, metrics, traces, dashboards or alerts.
---

# Observability

Read `infra/observability/README.md`.

Pipeline: Next.js / FastAPI / workers → JSON logs + OpenTelemetry → a light Alloy collector →
Grafana stack. On a constrained VPS, Loki and Grafana run off-VPS.

## The prohibition
Never log or trace API keys, cookies, document content or excerpts, prompts, LLM responses, user
questions, filenames, or email addresses. **This rule is not disableable in production.**

Fields are an allowlist; everything else is dropped. User identifiers are pseudonymized. An
automated test injects fake personal data and fails if it surfaces anywhere in logs or traces.

## What to log
Application errors, agent step transitions, worker failures, queue retries, auth denials — each
with `correlation_id`, `run_id`, `tenant_id` and nothing personal.

LLM traces carry only: identifiers, model, token count, duration, cost, error code.

## What to measure
CPU, RAM, disk · API P95 · queue depth · OCR pages per minute · provider cost · error rate ·
peak RSS · P50/P95/P99.

## Traces
One trace id from the request through the job, the LangGraph run, each LLM call, retrieval, and
export.

## Dashboards
VPS health · OCR performance · Agent workflow · LLM provider cost and latency · RAG retrieval
quality · security and audit.

## Off-VPS
Grafana, Loki, Qdrant, storage or backup outside the VPS require a signed DPA, a documented and
validated region, encryption, restricted access, and proven erasure — before activation.
