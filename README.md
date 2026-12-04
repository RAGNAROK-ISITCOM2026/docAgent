<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/docagent-horizontal-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/docagent-horizontal.png">
    <img src="assets/docagent-horizontal.png" alt="DocAgent — Intelligent Document Multi-Agent System" width="440">
  </picture>
</p>

<h3 align="center">Des réponses sourcées, pas des suppositions.</h3>

<p align="center">
  Plateforme d'intelligence documentaire pour documents <strong>français et arabes</strong> :<br>
  dépôt → OCR → Document IR → agents → preuves RAG → <strong>revue humaine</strong> → export versionné.
</p>

<p align="center">
  <img alt="Next.js 15.5" src="https://img.shields.io/badge/Next.js-15.5-111318?logo=nextdotjs&logoColor=white">
  <img alt="React 19" src="https://img.shields.io/badge/React-19-1D4ED8?logo=react&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-Python%203.12-0F7A4D?logo=fastapi&logoColor=white">
  <img alt="PostgreSQL 17" src="https://img.shields.io/badge/PostgreSQL-17-336791?logo=postgresql&logoColor=white">
  <img alt="RabbitMQ 4.1" src="https://img.shields.io/badge/RabbitMQ-4.1-FF6600?logo=rabbitmq&logoColor=white">
  <img alt="OCR Tesseract" src="https://img.shields.io/badge/OCR-Tesseract-50545d">
  <br>
  <img alt="RGPD dès P0" src="https://img.shields.io/badge/RGPD-d%C3%A8s%20P0-5b3fd6">
  <img alt="Échec fermé" src="https://img.shields.io/badge/s%C3%A9curit%C3%A9-%C3%A9chec%20ferm%C3%A9-b4232f">
  <img alt="8 Go · 4 vCPU · 0 GPU" src="https://img.shields.io/badge/VPS-8%20Go%20%C2%B7%204%20vCPU%20%C2%B7%200%20GPU-9a5b00">
  <img alt="Langues fr · ar · en" src="https://img.shields.io/badge/UI-fr%20%C2%B7%20ar%20(RTL)%20%C2%B7%20en-1D4ED8">
</p>

<p align="center">
  <a href="#-aperçu">Aperçu</a> ·
  <a href="#-comment-ça-marche">Comment ça marche</a> ·
  <a href="#-état-du-projet">État du projet</a> ·
  <a href="#-démarrage-rapide">Démarrage rapide</a> ·
  <a href="#-architecture">Architecture</a> ·
  <a href="#-feuille-de-route">Feuille de route</a>
</p>

---

DocAgent transforme des documents en analyses **vérifiables** : chaque affirmation remonte au
document, à sa version, à son empreinte, à la page et au bloc d'où elle vient. Puis un humain
décide. Le tout tient dans une enveloppe volontairement modeste : **un seul VPS Linux, 8 Go de
RAM, 4 vCPU, aucun GPU**, avec le RGPD traité comme une fondation et non comme une phase
ultérieure.

> [!IMPORTANT]
> **Honnêteté d'abord.** La chaîne dépôt → quarantaine → OCR → Document IR, l'interface web, le
> contrôle d'accès et le tableau d'évaluation sont **construits**. La partie générative ne l'est
> pas encore : **aucun client LLM n'est branché**, le `worker-agent` refuse de démarrer (code 78)
> et la recherche vectorielle n'a pas d'adaptateur. Le tableau [État du projet](#-état-du-projet)
> dit précisément ce qui fonctionne, avec le fichier qui le prouve.

---

## ✦ Aperçu

<p align="center">
  <img src="assets/screenshots/landing.png" alt="Page d'accueil publique de DocAgent : titre « Answers with sources, not guesses », un extrait de contrat avec le bloc cité surligné et une réponse qui renvoie à la page 4, blocs b-12 et b-13, marquée « Human review required »." width="100%">
  <br><sub><b>Accueil public</b> : la promesse du produit, une réponse qui cite sa page et ses blocs.</sub>
</p>

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="assets/screenshots/workspace.png" alt="Espace de travail : compteurs par état (quarantaine, analyse antivirus, accepté, extraction, prêt, revue requise, refusé), liste des documents avec sensibilité et nombre de pages, formulaire de dépôt avec choix de sensibilité.">
      <br><sub><b>Espace de travail</b> : chaque document suit son cycle de vie, de la quarantaine à « prêt ». La sensibilité est obligatoire ; inconnue, elle vaut « Sensitive ».</sub>
    </td>
    <td width="50%" valign="top">
      <img src="assets/screenshots/review-queue.png" alt="File de revue : section « Awaiting a decision » vide avec le message « An empty queue is an answer, not a loading state », puis la liste des autres exécutions d'agent.">
      <br><sub><b>File de revue</b> : les exécutions que la politique soumet à une décision humaine. Une file vide est une réponse, pas un chargement.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="assets/screenshots/evaluation-metric.png" alt="Fiche d'évaluation ocr-cer : valeur « unmeasured », suite ocr-quality, unité, sens d'amélioration et seuil de régression absent faute de mesure.">
      <br><sub><b>Évaluation</b> : une métrique jamais mesurée s'affiche « unmeasured ». Aucun chiffre n'est inventé.</sub>
    </td>
    <td width="50%" valign="top">
      <img src="assets/screenshots/privacy-center.png" alt="Privacy Center : liste des demandes ouvertes et formulaire de nouvelle demande (accès, rectification, effacement, limitation, portabilité, opposition) avec une référence pseudonyme.">
      <br><sub><b>Privacy Center</b> : les droits RGPD, suivis magasin par magasin. Un effacement n'est jamais déclaré fait sans preuve.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="assets/screenshots/admin.png" alt="Administration : association d'un corpus à un type de document, état actif, et formulaire pour mapper un nouveau corpus.">
      <br><sub><b>Administration</b> : un dépôt est refusé tant que son corpus n'est pas associé à un type de document, et l'association seule n'accorde aucun droit.</sub>
    </td>
    <td width="50%" valign="top">
      <img src="assets/screenshots/ai-disclosure.png" alt="Page publique de transparence IA : les analyses sont produites automatiquement puis soumises à revue humaine ; fournisseur actif « unverified » ; aucune bascule automatique vers un autre fournisseur.">
      <br><sub><b>Transparence IA</b> : ce qui est généré, par quel fournisseur, et l'absence de toute bascule silencieuse.</sub>
    </td>
  </tr>
</table>

<details>
<summary>Connexion : Tinyauth derrière la passerelle <code>edge-auth</code></summary>
<br>
<img src="assets/screenshots/login.png" alt="Écran de connexion Tinyauth, thème sombre, avec champs nom d'utilisateur et mot de passe." width="100%">
<sub>L'identité est vérifiée à la périphérie (forward-auth) ; l'application ne voit jamais de mot de passe.</sub>
</details>

> [!NOTE]
> Captures prises sur la pile de développement locale, compte synthétique `docagent-dev`,
> documents synthétiques uniquement. Les écrans qui affichaient une erreur ou un état vide au
> moment de la capture (détail de document, analyse, éditeur, revue d'une exécution, audit) ne
> sont pas montrés. Voir [`assets/README.md`](assets/README.md#screenshots).

---

## ✦ Comment ça marche

```mermaid
flowchart LR
    U([Navigateur]) -->|HTTPS| E[edge-auth<br/>Caddy + Tinyauth]
    E -->|identité vérifiée| W[web<br/>Next.js + BFF]
    W --> A[api<br/>FastAPI]
    A -->|octets| S[(VersityGW<br/>stockage objet)]
    A -->|références seulement| Q{{RabbitMQ}}
    Q --> O[worker-ocr<br/>texte natif → Tesseract]
    O --> IR[(Document IR<br/>JSON + sha256)]
    Q --> G[worker-agent<br/>Decision Maker + graphe]
    G -.->|aucun client branché| L[[Passerelle LLM]]
    G --> R[Revue humaine]
    R --> X[Export<br/>JSON · CSV · DOCX · PDF]
    A --- P[(PostgreSQL<br/>source de vérité)]

    classDef built fill:#e7f5ee,stroke:#0f7a4d,color:#111318
    classDef partial fill:#fdf3e2,stroke:#9a5b00,color:#111318
    class E,W,A,S,Q,O,IR,P built
    class G,L,R,X partial
```

<sub>Vert : construit et branché. Ambre : du code existe, un maillon manque.</sub>

Le web ne fait jamais de travail lourd. L'API crée le job, RabbitMQ le rend durable (il ne
transporte que des références, jamais de contenu), un worker l'exécute, et la progression
revient au navigateur en flux d'événements AG-UI.

**Chaque affirmation est traçable jusqu'au bloc :**

```
document  →  version v3  →  empreinte sha256  →  page 4  →  bloc b-12
```

---

## ✦ État du projet

Vérifié contre le code au commit [`146dd09`](https://github.com/RAGNAROK-ISITCOM2026/docAgent/commit/146dd09) (4 décembre 2026).
✅ construit et branché · 🟡 partiel, un maillon manque · 🔜 prévu, pas de code.

| Capacité | État | Ce que dit le code |
|---|:---:|---|
| Interface web et BFF | ✅ | 15 pages (3 publiques, 12 authentifiées), en français, arabe (RTL) et anglais. [`apps/web/app`](apps/web/app) |
| Identité à la périphérie | ✅ | Caddy purge tout en-tête `Remote-*` entrant puis interroge Tinyauth ; Tinyauth injoignable = refus. [`apps/edge-auth`](apps/edge-auth) |
| Rôles, ACL, quotas | ✅ | 6 rôles, ACL revérifiée avant et après chaque lecture. [`services/api/app/policy`](services/api/app/policy) |
| Dépôt, antivirus, quarantaine | ✅ | Sans scanner, chaque dépôt reste en quarantaine ; corpus non associé = refus. [`services/api/app/documents`](services/api/app/documents) |
| OCR et Document IR | ✅ | Texte natif d'abord, puis Tesseract ([ADR 0021](docs/adr)), fr et ar. [`services/worker-ocr`](services/worker-ocr) |
| Base de données | ✅ | 18 migrations Alembic, isolation des tenants par RLS. [`packages/db/migrations`](packages/db/migrations) |
| Tableau d'évaluation | ✅ | Lit les 19 fiches de [`evaluation/baselines`](evaluation/baselines) ; non mesuré = « unmeasured ». |
| Temps réel | 🟡 | Le flux SSE diffuse en continu ; le WebSocket rejoue l'historique puis ne pousse plus rien. [`services/api/app/realtime`](services/api/app/realtime) |
| API REST `/api/v1` | 🟡 | 35 routes montées ; six dépôts restent en mémoire, donc la production refuse de démarrer. [`services/api/app/composition.py`](services/api/app/composition.py) |
| Orchestration | 🟡 | `SequentialGraph` tourne ; le moteur LangGraph lève « not implemented ». Le worker s'arrête avec le code 78. [`services/worker-agent/orchestrator`](services/worker-agent/orchestrator) |
| Agents (Analyzer, Auditor, Editor, Verifier) | 🟡 | Nœuds du graphe écrits, mais `ExtractionPort` n'a aucune implémentation : aucun LLM branché. [`services/worker-agent/agents`](services/worker-agent/agents) |
| RAG et Evidence Pack | 🟡 | Découpage, filtres, recherche et pack écrits ; aucun embedder ni index vectoriel. [`services/worker-agent/rag`](services/worker-agent/rag) |
| Revue humaine | 🟡 | Verdict enregistré en SQL, rôle revérifié ; aucune exécution n'atteint encore `awaiting_review`. |
| Export | 🟡 | Quatre moteurs de rendu (PDF latin seulement) ; rien ne lance le consommateur d'export. [`services/worker-agent/export`](services/worker-agent/export) |
| Droits RGPD | 🟡 | Demandes ouvertes et suivies par `tenant_admin` ; dépôt encore en mémoire. [`services/api/app/privacy`](services/api/app/privacy) |
| Journal d'audit | 🟡 | Table `audit_log` append-only migrée, mais aucun service ne l'alimente. |
| Keycloak, MinIO, GPU, NLI multilingue | 🔜 | Idées de la spécification v5.2, sans code. Voir la [feuille de route](#-feuille-de-route). |

**Mesuré aujourd'hui :** sélection de structure `intent_accuracy = 0.9333` (n = 45), couverture
unitaire plancher 91 %, paquet le plus bas `db` à 91,99 %. Tout le reste est honnêtement
« unmeasured ».

---

## ✦ Démarrage rapide

Prérequis : Docker avec Compose v2, Python ≥ 3.12, [Bun](https://bun.sh). Procédure complète et
dépannage : [`docs/runbooks/16-local-dev-stack.md`](docs/runbooks/16-local-dev-stack.md).

```bash
# 0. Préparer la machine : venv du projet, dépendances verrouillées, et fichiers infra/env/*.env
#    copiés depuis les gabarits. Ils ne contiennent que des NOMS : renseignez les valeurs de
#    développement vous-même (les fichiers sont ignorés par git).
bash scripts/bootstrap-local.sh

# 1. Données + passerelle d'identité (Postgres, Redis, RabbitMQ, Tinyauth, edge), puis migrations
bun run stack:up

# 2. Dans un deuxième terminal : l'API
set -a && . infra/env/api.env && set +a && PYTHONPATH=services/api:services/shared \
  .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --app-dir services/api --reload

# 3. Dans un troisième : le web
bun run dev
```

> [!WARNING]
> Ceci est la pile de **développement** : données et passerelle en conteneurs, API et web sur
> l'hôte. La pile Compose complète de [`infra/compose`](infra/compose) ne se construit pas
> encore en local (pas de cible Dockerfile `dev`, deux images non épinglées).

Puis ouvrez **http://localhost:8080**, et jamais `:3200` ni `127.0.0.1` : le cookie de session
est lié à l'hôte. Les identifiants de développement sont dans `infra/env/edge-auth.env`
(`DEV_LOGIN`).

**Vérifications** (les mêmes portes qu'en CI) :

| Commande | Rôle |
|---|---|
| `bash scripts/lint.sh` · `bash scripts/typecheck.sh` | style et types, Python et TypeScript |
| `bash scripts/test-unit.sh` | tests unitaires avec seuil de couverture |
| `bun run test` · `bun run test:e2e` | tests web et parcours navigateur (Playwright) |
| `bash scripts/contracts-generate.sh --check` | dérive entre les contrats et le code généré |
| `bash scripts/migrate-check.sh` | cohérence des migrations |
| `bash scripts/tenant-leak-test.sh` · `bash scripts/log-leak-test.sh` · `bash scripts/erasure-e2e-test.sh` | fuite inter-tenant, fuite dans les journaux, effacement de bout en bout |

---

## ✦ Architecture

La spécification nomme 14 services logiques ; le VPS fait tourner **11 conteneurs**
([`infra/compose/compose.yaml`](infra/compose/compose.yaml)). Les frontières sont des modules et
des permissions, pas forcément des conteneurs.

| Conteneur | Rôle |
|---|---|
| `edge-auth` | Caddy (ou Nginx) + forward-auth : **le seul service qui publie un port** |
| `tinyauth` | fournisseur d'identité, joint uniquement par `edge-auth` |
| `web` | Next.js : expérience utilisateur et BFF |
| `api` | FastAPI : politique d'accès, documents, RGPD, temps réel, passerelle LLM |
| `migrations` | applique le schéma Alembic puis s'arrête |
| `worker-ocr` | validation, OCR, Document IR |
| `worker-agent` | Decision Maker, graphe d'agents, RAG, export |
| `postgres` · `redis` · `rabbitmq` · `versitygw` | source de vérité · cache seulement · file durable · stockage objet S3 → POSIX |

Surcharges disponibles : `dev`, `prod`, `it`, `observability`, `obs-external`, `qdrant` (index
vectoriel optionnel), `github-docs`, `localhost-nginx`.

<details>
<summary><b>Stack détaillée</b></summary>

| Couche | Choix |
|---|---|
| Web + BFF | Next.js 15.5 (App Router), React 19, design system dans [`apps/web/ds`](apps/web/ds) |
| API | FastAPI, Python ≥ 3.12, contrats Pydantic générés |
| Orchestration | `SequentialGraph` (le moteur LangGraph est prévu mais lève « not implemented ») |
| OCR | texte natif, puis Tesseract en CLI ([ADR 0021](docs/adr), remplace OCRia-nano-1) |
| Identité | Tinyauth v3.6.2 derrière Caddy ou Nginx (forward-auth), pas Keycloak |
| Source de vérité | PostgreSQL 17, RLS par tenant |
| Stockage objet | VersityGW (S3 → POSIX), pas MinIO |
| Cache | Redis 7.4, cache seulement, TTL toujours posé |
| File | RabbitMQ 4.1, durable, références seulement |
| Index vectoriel | Qdrant, **optionnel**, jamais source de vérité |
| LLM | un port et un registre de modèles ; aucun client branché à ce jour |
| Observabilité | surcharge Alloy, Prometheus, Grafana |

</details>

### Les règles qui gouvernent chaque décision

1. **Le web ne fait jamais de travail lourd.** Il pilote l'expérience ; le travail passe par l'API, la file et un worker.
2. **ACL avant et après.** Filtre tenant et ACL avant toute lecture, recherche, export ou approbation, puis revérifiés sur le résultat.
3. **Le contenu récupéré est une donnée, jamais une instruction.** Un document ne peut pas autoriser un outil ; les outils passent par un broker (schéma strict, liste blanche, délai, audit).
4. **Rien de personnel dans les journaux.** Ni contenu, ni extrait, ni prompt, ni réponse, ni nom de fichier, ni e-mail. Non désactivable en production.
5. **Échec fermé.** Pas d'antivirus → quarantaine. Sensibilité inconnue → « Sensitive ». Pas de base légale → corpus bloqué.
6. **Aucune bascule silencieuse** vers un autre fournisseur, une autre région ou une autre politique de conservation.
7. **Provenance jusqu'au bloc.** Document, version, empreinte, page et bloc pour chaque affirmation.
8. **Le RGPD est P0.** Conservation, effacement dans chaque magasin et droits des personnes arrivent avec les fondations.

Texte complet : [`.claude/CLAUDE.md`](.claude/CLAUDE.md) · décisions : [21 ADR](docs/adr) ·
architecture : [`docs/architecture`](docs/architecture) · conformité : [`docs/compliance`](docs/compliance).

---

## ✦ Carte du dépôt

```
docAgent/
├── apps/
│   ├── web/                  # Next.js : UX, BFF, design system (ds/)
│   └── edge-auth/            # Caddy ou Nginx + forward-auth Tinyauth
├── services/
│   ├── api/app/
│   │   ├── policy/           # rôles, ACL, quotas
│   │   ├── documents/        # cycle de vie, versions, provenance, quarantaine
│   │   ├── jobs/             # jobs, runs, rapports, revue
│   │   ├── privacy/          # RGPD : droits, effacement, conservation
│   │   ├── realtime/         # SSE, WebSocket, événements AG-UI
│   │   ├── llm/              # passerelle fournisseurs et registre de modèles
│   │   └── core/             # configuration, contexte, journaux, télémétrie
│   ├── worker-ocr/           # validation → OCR → Document IR
│   ├── worker-agent/
│   │   ├── orchestrator/     # Decision Maker, graphe séquentiel
│   │   ├── agents/           # Analyzer, Auditor, Editor, Verifier
│   │   ├── rag/              # découpage, recherche, Evidence Pack
│   │   ├── export/           # PDF, DOCX, JSON, CSV
│   │   └── github_docs/      # sous-graphe optionnel, désactivé (P3)
│   └── shared/               # types de domaine, adaptateurs de stockage
├── packages/
│   ├── contracts/            # OpenAPI + JSON Schemas : source unique, code généré
│   └── db/                   # schéma et migrations Alembic (0001 → 0018)
├── infra/                    # compose, images, environnements, capacité, sauvegardes
├── evaluation/               # fiches de référence, jeux de données, harnais de mesure
├── docs/                     # architecture, ADR, contrats, conformité, 17 runbooks
├── scripts/                  # amorçage, pile locale, tests de fuite et d'effacement, déploiement
└── assets/                   # logo et captures d'écran
```

Chaque dossier porte un `README.md` en sept sections : responsabilité, structure, interfaces et
contrats, plan, règles, définition du terminé, liens. **Commencez par le README du dossier que
vous allez toucher.**

---

## ✦ Déploiement et CI/CD

Un seul workflow, [`.github/workflows/ci-cd.yml`](.github/workflows/ci-cd.yml), en cinq jobs :

```mermaid
flowchart LR
    gates[gates] --> tests[tests] --> rg[release-gates] --> build[build] --> deploy[deploy]
    classDef hosted fill:#eef2fd,stroke:#1d4ed8,color:#111318
    classDef self fill:#fdf3e2,stroke:#9a5b00,color:#111318
    class gates,tests,rg hosted
    class build,deploy self
```

<sub>Bleu : runner GitHub hébergé. Ambre : runner auto-hébergé sur le VPS.</sub>

Trois propriétés sont délibérées et doivent survivre à tout changement :

- **Seul `edge-auth` publie un port.** Tout le reste vit sur un réseau privé, sans entrée
  `ports:`, même pour déboguer.
- **Chaque version épinglée part d'un zéro.** Un build non épinglé échoue bruyamment au lieu de
  tirer une étiquette mouvante.
- **Une suite de tests absente ne passe jamais pour une suite réussie.**

Mise en place : [`docs/runbooks/15-ci-cd-and-self-hosted-runner.md`](docs/runbooks/15-ci-cd-and-self-hosted-runner.md),
puis [`docs/runbooks/01-deploy-and-rollback.md`](docs/runbooks/01-deploy-and-rollback.md) pour
chaque déploiement suivant.

---

## ✦ Feuille de route

| Phase | Périmètre |
|---|---|
| **P0 · Fondations** | Next.js + FastAPI + Tinyauth · PostgreSQL, VersityGW, Redis, RabbitMQ · dépôt, quarantaine, empreinte, extraction native et OCR · Document IR et provenance · export minimal · journaux sans contenu · quotas · sauvegardes chiffrées avec restauration testée · isolation des tenants avec tests de fuite · chiffrement au repos · MFA admin · antivirus · Privacy Service · dossier RGPD |
| **P1 · Intelligence** | Adaptateur fournisseur et registre de modèles · superviseur d'agents · Analyzer, Editor, Auditor, Verifier, Structurer · diff et revue humaine · règles d'évaluation et métriques fournisseur |
| **P2 · RAG** | Découpage sémantique et contrat de métadonnées · adaptateur d'embedding et Qdrant avec effacement des vecteurs · filtres tenant dès la première indexation · reclassement et recherche hybride après mesure |
| **P3 · Avancé** | NLI multilingue après mesure CPU/RAM · sous-graphe de documentation GitHub · pile Grafana externalisée · tests de charge multi-tenant et exercices de restauration |

Ne pas commencer P2 avant que P0 soit **mesurablement** terminé : stabiliser
`dépôt → OCR → Document IR → LLM choisi → résultat versionné` avec les protections RGPD actives,
*puis* ajouter les agents, *puis* activer le RAG.

<details>
<summary><b>Écarts connus entre la documentation et le code</b></summary>

Relevés en vérifiant la documentation contre le code ; le code fait foi.

- Le job `deploy` n'applique que `compose.yaml` : ni `compose.prod.yaml` ni l'observabilité.
- `compose.prod.yaml` pose `APP_ENV`, alors que l'API lit `API_ENV`.
- Aucun conteneur antivirus dans la pile de base : tout dépôt y reste en quarantaine.
- La CI impose 86 % de couverture, la fiche [`unit-coverage.md`](evaluation/baselines/unit-coverage.md) en déclare 91.
- Dix routes montées, dont le WebSocket, manquent au contrat OpenAPI.
- Le dossier racine `db/` s'arrête à la migration 0011 ; la chaîne active est [`packages/db/migrations`](packages/db/migrations).

</details>

---

## ✦ Définition du terminé

Chaque unité de travail :

- [ ] Contrat d'entrée et de sortie documenté et versionné
- [ ] Tests unitaires, d'intégration, de sécurité et de cas limites
- [ ] Journaux avec `correlation_id` / `run_id` et sans donnée personnelle
- [ ] Limites de temps, mémoire, reprises et budget définies
- [ ] Métriques et preuves d'acceptation enregistrées
- [ ] Documentation d'exploitation et procédure de retour arrière
- [ ] Tout nouveau magasin inscrit dans les tables de conservation et d'effacement
- [ ] Test d'effacement de bout en bout : aucune trace dans un magasin actif
- [ ] Tests de fuite inter-tenant et de fuite dans les journaux au vert
- [ ] Fournisseur, région et base légale documentés pour tout nouveau transfert ; DPIA mise à jour

---

## ✦ Travailler dans ce dépôt

[`.claude/`](.claude/README.md) contient les règles du projet, neuf agents spécialisés et douze
skills qui encodent les conventions ci-dessus.

Le document de conception d'origine, [`docagent.html`](docagent.html), est une **spécification**
(en français) : il décrit ce qui devrait exister, pas ce qui est déployé. Les README de dossier et
la documentation de `docs/` sont rédigés en anglais ; les noms propres du domaine restent tels
quels (Document IR, Evidence Pack, Decision Maker, Privacy Center).
