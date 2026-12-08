# 0022 - WeasyPrint renders designed PDF exports
Status: accepted
Date: 2026-12-08
Deciders: maintainer
Spec sections: 06, 07, 11, 12
Phase: P1

## Context

The export worker (`services/worker-agent/export/`, deployment unit `worker-agent`, container
`worker-export`) rendered PDF with a hand-written PDF 1.4 writer and the base-14 Helvetica font.
It had no dependency and its bytes were deterministic, but, as *implemented*:

- every right-to-left document was refused (`renderer_for`: "no PDF engine in this deployment
  supports right-to-left text"), because Arabic needs an embedded font, the bidi algorithm and a
  shaper, none of which the standard library provides;
- every character outside cp1252 was refused ("text is not representable in the engine's font
  encoding"), so an Arabic quotation inside a French report also failed;
- the look was a monospaced-width dump of i18n keys (`report.section.findings`) and ids.

The French design source ([`../../docagent.html`](../../docagent.html)) makes FR/AR/RTL a product
requirement and specifies PDF among the export formats; it does not name an engine. Judges and
reviewers need exports a person can read, in Arabic as well as French. The maintainer approved
two new dependencies for this on 2026-12-08, together with the system libraries they need in the
export container.

The VPS envelope is 8 GB RAM / 4 vCPU / 0 GPU with >= 1 GB kept free. The `worker-export`
container was allocated 192m, 0.25 CPU, one export at a time, no egress
([`../../infra/capacity/budget.md`](../../infra/capacity/budget.md)).

## Decision

The export worker renders PDF from escaped HTML and local CSS with WeasyPrint (`weasyprint==70.0`)
in three designed themes — `classique`, `moderne`, `rapport` — chosen by the export's `theme`, and
builds the `original` theme (the uploaded PDF's own pages, a note on each cited page, the report
appended) with pypdf (`pypdf==7.1.1`); both live in the worker's optional `pdf` extra, and a missing
engine refuses the export (`export_renderer_unavailable`, `reason=engine_unavailable`), never falls
back to another look.

Constraints that are part of the decision:

- Every document value is HTML-escaped; the template references no URL; WeasyPrint's URL fetcher
  refuses every URL and a refused fetch is fatal to the render. Fonts are resolved by fontconfig
  from the image's own font packages and embedded as subsets. WeasyPrint and fontTools log
  records are discarded, because a warning there can quote a URL or a CSS value.
- No clock in the PDF: the date printed is the review decision's, the export timestamp stays in
  the manifest. Renders of the same input carry the same pages and text (tested), but are not
  guaranteed byte-identical: WeasyPrint's object order varied between two renders on the CI runner.
- The worker still holds no object-store credential. For `original`, the API serves the source
  over `GET /internal/v1/exports/{export_id}/source`, read as the requester with the ACL checked
  before and after the read ([`../contracts/review-notes/0006-export-theme.md`](../contracts/review-notes/0006-export-theme.md)).

## Options rejected

- **Keep the standard-library engine** — it cannot render Arabic or any non-cp1252 text, which
  makes the PDF format unusable for a bilingual FR/AR product; DOCX was the only Arabic path.
- **ReportLab** — draws text at coordinates; Arabic needs a separate reshaper plus a bidi library
  and per-run font switching done by hand, and a themed layout (cover, contents with page numbers,
  running header and footer, cards) would be hand-placed geometry. WeasyPrint gets shaping and bidi
  from Pango/HarfBuzz and the layout from CSS paged media, which is also what makes three themes
  three stylesheets rather than three renderers.
- **A headless browser (Chromium) for HTML to PDF** — several hundred MB of image and RAM, a
  sandbox that wants privileges the hardened container does not grant, and a JavaScript engine in
  a process that handles untrusted document text.
- **An external rendering service** — moves document content off the VPS, which needs a DPA and
  an ADR of its own; nothing here justifies it.

## Consequences

- Easier: Arabic and mixed-script PDFs render; a new look is a stylesheet in
  `export/renderers/pdf_css.py`; section titles print in fr/ar/en instead of i18n keys.
- Harder: the `worker-agent` image now carries Pango, HarfBuzz, fontconfig and the DejaVu and Noto
  font packages (size not measured), and the image build depends on Debian package availability.
- Memory: a render at the export body bound peaked at 189 MiB RSS on a workstation, so
  `worker-export` went from 192m to 320m; that widens the existing VPS floor violation by 128m
  (budget.md section 2). Watched by `docker exec … cat /sys/fs/cgroup/memory.peak` on the VPS.
- Time: 5–6 s per render at the body bound uncapped on a workstation; at 0.25 CPU expect about four
  times that, inside the 300 s export lease. `ExportLimits.timeout_ms` is not enforced in-process.
- `original` annotates pages, not blocks: citations carry no coordinates, so a page-level note
  names the cited blocks. A block highlight needs the Document IR's boxes on the result route.

## Compliance impact

No new store, no new sub-processor, no transfer off the VPS — but the `original` theme is a new
internal data flow and a second copy of the document:

- the whole upload moves from object storage through the API to `worker-export` (memory only) for
  one render, and the artefact, which contains every source page, is held in
  `export_artifacts.content` for the existing 7 days and erased with the document
  ([`../../packages/db/schema/retention.md`](../../packages/db/schema/retention.md),
  [`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md));
- a Sensitive document (or one of unknown sensitivity) is never exported whole: the source route
  refuses it (`source_sensitive`)
  ([`../compliance/08-data-sensitivity-policy.md`](../compliance/08-data-sensitivity-policy.md) §6);
- the source is served only to the worker holding the export's lease, as the requester, with
  freeze and open-erasure refusals before and after the read; active content is stripped from the
  copy; nothing parsed from it reaches a log;
- DPIA screening entry added
  ([`../compliance/12-dpia-screening.md`](../compliance/12-dpia-screening.md) §4).

Package metadata gives WeasyPrint `BSD License` and pypdf `BSD-3-Clause`; the font packages are
free font licences (DejaVu: Bitstream Vera derivative; Noto: SIL OFL 1.1). Those are upstream
declarations and have not been legally re-reviewed here.

## Verification

- `services/worker-agent/export/tests/test_pdf.py` — each theme renders a readable PDF, Arabic
  renders with embedded fonts, an injected `<img>` fetches nothing and prints as text, the fetcher
  refuses every URL, a missing engine refuses with `engine_unavailable`, renders are deterministic.
- `services/worker-agent/export/tests/test_pdf_original.py` — page count is source + appendix,
  annotations sit on cited pages only, non-PDF / encrypted / unreadable sources are refused.
- `services/api/tests/transport/test_export_source.py` — tenant mismatch, ACL denial (404, never
  403), lease not held, Sensitive refused, art. 18 freeze, open erasure, non-PDF, oversize,
  withdrawn approval, no content in logs, and the happy path of the source route.
- `test_pdf_original.py` also covers: page bound before copy, decompression bomb, active content
  stripped, no value from a hostile file in any log.
- Not verified: the Docker image build with the new packages, and RSS / timing on the VPS.

## Related

- [`README.md`](README.md) — the ADR rules and lifecycle
- [`index.md`](index.md) — the decision index
- [`0004-no-generative-llm-weights-on-the-vps.md`](0004-no-generative-llm-weights-on-the-vps.md) —
  the same discipline about what runs on the VPS
- [`../../services/worker-agent/export/README.md`](../../services/worker-agent/export/README.md)
