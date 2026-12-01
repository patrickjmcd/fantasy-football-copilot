"""The broadcast theme for report pages: one <head> and page frame for every
report (The Morning Line, Roster Malpractice, The Bubble Watch).

Reports inline `static/ff.css` so each archived edition keeps the look it
was published with; the site's own index pages link `/static/ff.css`.
The `ff:league` / `ff:accent` meta tags let the index show the league's
display name and color.
"""

from __future__ import annotations

import html
from pathlib import Path

CSS_PATH = Path(__file__).resolve().parent / "static" / "ff.css"
FONTS_HREF = ("https://fonts.googleapis.com/css2?family=Barlow+Condensed:ital,wght@0,600;0,700;0,800;1,700;1,800"
              "&family=Barlow:wght@400;500;600;700&display=swap")


def page_head(title: str, league_name: str, accent: str) -> str:
    """Everything from <!doctype> through the opening <div class="bc-wrap">."""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<meta name="ff:league" content="{html.escape(league_name)}">
<meta name="ff:accent" content="{html.escape(accent)}">
<title>{html.escape(title, quote=False)}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="{FONTS_HREF}">
<style>
{CSS_PATH.read_text()}
</style>
</head>
<body style="--accent:{html.escape(accent)}">
<div class="bc-wrap">
"""


def top_bar(slug: str, league_name: str, label: str) -> str:
    """The network bug, a link back to the league page, and the report's label."""
    return (f'<nav class="bc-top"><a class="bc-bug" href="/">FF.PMCD.DEV</a>'
            f'<span class="bc-crumb"><a href="/{html.escape(slug)}/">{html.escape(league_name, quote=False)}</a></span>'
            f'<span class="bc-live">{html.escape(label, quote=False)}</span></nav>')


def page_foot(footer_html: str) -> str:
    return f'<footer class="bc-foot">{footer_html}</footer>\n</div>\n</body>\n</html>\n'
