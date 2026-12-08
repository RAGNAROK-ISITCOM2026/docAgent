"""The three designed PDF looks, as local CSS. No `@import`, no `url()`: nothing to fetch.

Fonts are named, never downloaded: fontconfig resolves them from the image's own font packages
(`infra/docker/worker-agent.Dockerfile`), and WeasyPrint embeds the subset it used. Each stack
ends on a family with Arabic coverage, so an Arabic run in a Latin face still gets glyphs.
"""

from __future__ import annotations

from typing import Final

from ..model import ExportTheme

_SERIF: Final = '"DejaVu Serif", "Noto Serif", "Noto Naskh Arabic", "DejaVu Sans", serif'
_SANS: Final = '"DejaVu Sans", "Noto Sans", "Noto Sans Arabic", "Noto Naskh Arabic", sans-serif'
_ARABIC: Final = '"Noto Naskh Arabic", "Noto Sans Arabic", "DejaVu Sans", sans-serif'
_MONO: Final = '"DejaVu Sans Mono", "Noto Sans Mono", monospace'

# Shared by every theme: direction, the inert-text rules and the id/reference typography.
_BASE: Final = f"""
html {{ font-size: 10.5pt; }}
body {{ margin: 0; color: #1a1a1a; line-height: 1.45; }}
html[dir="rtl"] body {{ font-family: {_ARABIC}; }}
p {{ margin: 0 0 0.45em 0; overflow-wrap: anywhere; }}
.ref, .meta-value, .chip {{ font-family: {_MONO}; font-size: 0.82em; }}
.ref, .meta-value {{ unicode-bidi: isolate; direction: ltr; }}
.note {{ font-style: italic; color: #555; }}
.unsupported-note {{ border-inline-start: 3pt solid #b42318; padding: 2pt 6pt;
  color: #7a1a12; background: #fdf0ee; }}
.badge {{ font-size: 0.75em; text-transform: uppercase; letter-spacing: 0.06em; }}
.status-unsupported .badge {{ color: #b42318; }}
.status-partial .badge {{ color: #9a6700; }}
.status-supported .badge {{ color: #1a7f37; }}
.citations {{ list-style: none; margin: 0.4em 0 0 0; padding: 0; }}
.proof table, .sources table {{ border-collapse: collapse; width: 100%; }}
.proof td, .sources td, .sources th {{ padding: 2pt 4pt; vertical-align: top;
  border-bottom: 0.5pt solid #ccc; text-align: start; }}
h1, h2, h3 {{ page-break-after: avoid; }}
section.section {{ page-break-inside: auto; }}
"""

_CLASSIQUE: Final = f"""
@page {{ size: A4; margin: 28mm 26mm 30mm 26mm;
  @bottom-center {{ content: counter(page) " / " counter(pages);
    font-family: {_SERIF}; font-size: 8.5pt; color: #666; }} }}
body {{ font-family: {_SERIF}; counter-reset: section; }}
.doc-header {{ border-bottom: 1pt solid #1a1a1a; margin-bottom: 14pt; padding-bottom: 6pt; }}
.doc-header h1 {{ font-size: 20pt; font-weight: normal; margin: 0 0 4pt 0; letter-spacing: 0.02em; }}
.meta {{ color: #555; font-size: 8.5pt; }}
section.section {{ margin: 0 0 14pt 0; }}
section.section h2 {{ font-size: 13pt; font-weight: bold; margin: 12pt 0 3pt 0; }}
section.section h2::before {{ counter-increment: section; content: counter(section) ". "; }}
.badge {{ color: #555; }}
.citations li {{ font-size: 8.5pt; color: #444; margin: 1pt 0; }}
.proof, .sources {{ margin-top: 16pt; border-top: 0.5pt solid #888; padding-top: 6pt; }}
.proof h2, .sources h2 {{ font-size: 11pt; font-variant: small-caps; margin: 0 0 4pt 0; }}
"""

_MODERNE: Final = f"""
@page {{ size: A4; margin: 18mm 16mm 20mm 16mm;
  @bottom-right {{ content: counter(page); font-family: {_SANS}; font-size: 8pt;
    color: #0f766e; }} }}
body {{ font-family: {_SANS}; }}
.doc-header {{ background: #0f766e; color: #fff; padding: 12pt 14pt; border-radius: 6pt;
  margin-bottom: 14pt; }}
.doc-header h1 {{ font-size: 19pt; margin: 0 0 4pt 0; font-weight: bold; }}
.doc-header .meta {{ color: #ccfbf1; font-size: 8.5pt; }}
section.section {{ border: 0.75pt solid #d0d7de; border-radius: 6pt; padding: 8pt 11pt;
  margin: 0 0 9pt 0; background: #fbfdfd; }}
html[dir="ltr"] section.section {{ border-left: 3pt solid #0f766e; }}
html[dir="rtl"] section.section {{ border-right: 3pt solid #0f766e; }}
section.section h2 {{ font-size: 12.5pt; margin: 0 0 3pt 0; color: #0f766e; }}
.chip {{ display: inline-block; background: #ccfbf1; color: #134e4a; border-radius: 8pt;
  padding: 1pt 6pt; margin: 2pt 3pt 0 0; unicode-bidi: isolate; direction: ltr; }}
.citations li {{ display: inline; }}
.proof, .sources {{ border-radius: 6pt; background: #f0fdfa; padding: 8pt 11pt;
  margin-top: 10pt; }}
.proof h2, .sources h2 {{ font-size: 11pt; color: #0f766e; margin: 0 0 4pt 0; }}
"""

_RAPPORT: Final = f"""
@page {{ size: A4; margin: 24mm 20mm 22mm 20mm;
  @top-left {{ content: string(doc-title); font-family: {_SANS}; font-size: 8pt; color: #1e3a5f; }}
  @top-right {{ content: string(run-ref); font-family: {_MONO}; font-size: 7.5pt; color: #555; }}
  @bottom-center {{ content: counter(page) " / " counter(pages); font-family: {_SANS};
    font-size: 8pt; color: #1e3a5f; border-top: 0.5pt solid #1e3a5f; width: 100%; }} }}
@page cover {{ margin: 0; @top-left {{ content: none; }} @top-right {{ content: none; }}
  @bottom-center {{ content: none; border: none; }} }}
body {{ font-family: {_SANS}; }}
.cover {{ page: cover; height: 297mm; background: #1e3a5f; color: #fff; padding: 60mm 24mm 0 24mm;
  box-sizing: border-box; page-break-after: always; }}
.cover h1 {{ font-size: 28pt; margin: 0 0 6pt 0; string-set: doc-title content(); }}
.cover .subtitle {{ font-size: 12pt; color: #c7d7ea; margin-bottom: 30pt; }}
.cover table {{ border-collapse: collapse; font-size: 10pt; }}
.cover td {{ padding: 3pt 10pt 3pt 0; color: #fff; }}
.cover .run-ref {{ string-set: run-ref content(); }}
.toc {{ page-break-after: always; }}
.toc h2 {{ font-size: 15pt; color: #1e3a5f; border-bottom: 1.5pt solid #1e3a5f; }}
.toc ol {{ padding-inline-start: 14pt; }}
.toc a {{ color: #1a1a1a; text-decoration: none; }}
.toc a::after {{ content: leader('.') target-counter(attr(href), page); }}
.doc-header {{ display: none; }}
section.section h2 {{ font-size: 14pt; color: #1e3a5f; border-bottom: 0.75pt solid #9fb3c8;
  padding-bottom: 2pt; margin: 14pt 0 5pt 0; }}
.citations {{ border: 0.75pt solid #9fb3c8; background: #f3f6fa; padding: 5pt 8pt;
  border-radius: 3pt; margin-top: 6pt; }}
.citations li {{ font-size: 8.5pt; margin: 1pt 0; }}
.proof, .sources {{ margin-top: 14pt; }}
.proof h2, .sources h2 {{ font-size: 13pt; color: #1e3a5f; }}
"""

_THEMES: Final[dict[ExportTheme, str]] = {
    ExportTheme.CLASSIQUE: _CLASSIQUE,
    ExportTheme.MODERNE: _MODERNE,
    ExportTheme.RAPPORT: _RAPPORT,
}


def stylesheet(theme: ExportTheme) -> str:
    """The full stylesheet of a designed theme. `original` has none: it keeps the source pages."""
    return _BASE + _THEMES[theme]


DESIGNED_THEMES: Final = frozenset(_THEMES)

__all__ = ["DESIGNED_THEMES", "stylesheet"]
