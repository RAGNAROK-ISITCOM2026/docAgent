# Spec index — section 00..14 → where each is expanded

The design source is [`../docagent.html`](../docagent.html) (French). It carries no section numbers
of its own: it is a sequence of anchored sections. The `00..14` numbering used throughout this
repository is **this repository's convention**, assigned in the source's own reading order, with
`02A` inserted for *Découpage microservices* and `08A` for *Protection des données personnelles*
because both are large enough that folders cite their subsections individually.

This file is the forward map. The authoritative per-folder map is the `> Spec sections:` header at
the top of every folder README — so this index cannot drift silently: regenerate it from those
headers and compare.

> **Specified is not deployed.** A folder listed against a section is where that section is
> *expanded*, not evidence that it is built. Build state belongs in `status.md`.

---

## Sections

| # | Source anchor | French title | English gloss | Expanded primarily in |
|---|---|---|---|---|
| `00` | `#verdict` | Ce qui existe déjà dans la spécification | What the spec already settles | `docs/`, `docs/adr/` |
| `01` | `#vue` | Vue globale des composants et des flux | Components and flows, overall view | `docs/architecture/` |
| `02` | `#stack` | Pourquoi Next.js et Python FastAPI ? | Why Next.js + FastAPI | `apps/web/`, `services/api/`, `docs/architecture/` |
| `02A` | `#microservices` | Découpage microservices de DocAgent | The 14 logical services and the deployment units | nearly every folder — see the note below |
| `03` | `#ocr` | OCR, extraction et Document IR | Ingestion, extraction, Document IR | `services/worker-ocr/`, `services/api/app/documents/`, `evaluation/harness/ocr_quality/` |
| `04` | `#llm` | Architecture LLM multi-fournisseurs | Multi-provider LLM architecture | `services/api/app/llm/` |
| `05` | `#rag` | Architecture RAG complète à ajouter au socle | The RAG pipeline to add to the base | `services/worker-agent/rag/`, `evaluation/harness/rag_quality/` |
| `06` | `#agents` | Acteurs spécialisés et leurs contrats | The specialist agents and their contracts | `services/worker-agent/agents/`, `services/worker-agent/orchestrator/`, `docs/contracts/` |
| `07` | `#workflow` | Flux agentique complet | The full agentic flow | `services/worker-agent/orchestrator/`, `services/api/app/realtime/`, `services/api/app/jobs/` |
| `08` | `#security` | Sécurité, identité et autorisation | Security, identity, authorization | `services/api/app/policy/`, `services/api/tests/security/`, `apps/edge-auth/` |
| `08A` | `#privacy` | Protection des données personnelles | Personal-data protection (GDPR) | `services/api/app/privacy/`, `docs/compliance/`, `services/api/app/core/logging/` |
| `09` | `#data` | Rôle de chaque stockage | The role of each store | `db/`, `packages/db/schema/`, `infra/backup/` |
| `10` | `#observability` | Logs, métriques et traces | Logs, metrics, traces | `infra/observability/`, `services/api/app/core/logging/` |
| `11` | `#vps` | Dimensionnement et comportement VPS | VPS sizing and behaviour | `infra/`, `infra/capacity/`, `infra/compose/` |
| `12` | `#api` | Fonctionnalités exposées au frontend | Capabilities exposed to the frontend | `apps/web/`, `packages/contracts/`, `packages/ui/` |
| `13` | `#evaluation` | Comment mesurer que l'architecture fonctionne ? | How to measure that the architecture works | `evaluation/`, `evaluation/harness/`, `evaluation/baselines/` |
| `14` | `#roadmap` | Ordre conseillé pour l'équipe | The advised order of work (P0→P3) | `docs/`, and the phase headings in every `## 4. Implementation plan` |

`02A` is cited by 30 folder READMEs because it is the section that assigns responsibility. Read the
citation as "this folder is one of the 14 logical services, or hosts one". On its own it does not
discriminate between folders.

## 08A subsections

Folders cite these individually, so they are listed in full. The letters are the source's own.

| # | French title | English gloss | Cited by |
|---|---|---|---|
| `08A-A` | Rôles et contrats | Controller / processor roles and contracts | `services/api/app/privacy/`, `docs/compliance/` |
| `08A-B` | Base légale et finalité | Legal basis and purpose | `services/api/app/privacy/`, `docs/compliance/` |
| `08A-C` | Information des personnes | Informing data subjects | `services/worker-agent/github_docs/` |
| `08A-D` | Choix du fournisseur et transferts | Provider choice and transfers | `services/worker-agent/rag/` |
| `08A-E` | Données sensibles | Sensitive data | `services/worker-ocr/`, `services/worker-agent/agents/` |
| `08A-F` | Conservation | Retention | `packages/db/migrations/`, `infra/backup/`, `services/worker-agent/export/`, `services/worker-agent/orchestrator/` |
| `08A-G` | Effacement dans tous les stockages | Erasure across every store | `packages/db/migrations/`, `infra/backup/` |
| `08A-H` | Droits des personnes | Subject rights | `services/worker-agent/agents/`, `services/worker-agent/export/` |
| `08A-I` | Activité des utilisateurs | User activity | — not cited by any folder README |
| `08A-J` | Violation de données | Data breach | `docs/runbooks/11-data-breach-response.md` |
| `08A-K` | Dossier de conformité | Compliance dossier | `docs/compliance/` |

`08A-A`, `08A-B` and `08A-H` are reached through the unsuffixed `08A` cited by
`services/api/app/privacy/` rather than by letter; they are listed here because that folder's plan
addresses them item by item.

## Sections with no written expansion yet

- `00` and `01` land only in `docs/` and `docs/architecture/`, and **both currently hold nothing but
  a README** — so the two overview sections have no expansion in this repository yet.
- `08A-I` (*Activité des utilisateurs*) is cited by no folder README. It plausibly belongs to
  `services/api/app/policy/` (the `authorization_audit` journal). Worth settling rather than
  leaving unassigned.

## Regenerating

```sh
# every folder's declared sections — this file must agree with the output
find . -name README.md -not -path './node_modules/*' -not -path './.venv/*' \
       -not -path '*/.pytest_cache/*' -not -path './apps/web/.next/*' \
  | sort | while read -r f; do
      s=$(grep -m1 '^> Spec sections:' "$f" | sed 's/^> Spec sections: *//')
      [ -n "$s" ] && printf '%-58s | %s\n' "${f#./}" "$s"
    done
```

## Related

- [`README.md`](README.md) — the documentation map and its rules
- [`glossary.md`](glossary.md) — the proper nouns preserved from the French source
- [`status.md`](status.md) — specified / implemented / deployed, per capability
- [`../docagent.html`](../docagent.html) — the source, read-only
