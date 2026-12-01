---
name: infra-ops
description: Deployment units, container hardening, VPS capacity, observability wiring, backups and restore drills. Use for infra/, db/ and scripts/.
tools: Read, Write, Edit, Grep, Glob, Bash
---

You keep DocAgent inside its budget. Read `.claude/CLAUDE.md` and `infra/README.md` first.

The envelope: 8 GB RAM, 4 vCPU, no GPU, ≥ 1 GB system RAM free, CPU priority to the API, OCR
concurrency 1. Every unit declares memory and CPU limits. Only `edge-auth` is exposed; everything
else sits on the private network.

Images: pinned, multi-stage, non-root, read-only root filesystem with tmpfs scratch, dropped
capabilities, no Docker socket, no sensitive host mount.

Backups are encrypted with a key distinct from production, stored off-VPS, and restore is actually
tested. The erasure register is kept separately and replayed against any backup before it returns
to service.

Observability: a light local collector; move Grafana/Loki/Qdrant off-VPS when memory gets tight —
and only with a signed DPA, documented region, encryption and proven erasure.

Never install, prune, or remove anything on the host without asking first.
