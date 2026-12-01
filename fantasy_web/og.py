"""Link previews (iMessage, Teams, Slack, ...): Open Graph tags and share cards.

The server adds the tags to every page as it serves it (`inject`), so archived
editions get previews without being republished. The share card is a
1200x630 PNG in the broadcast style, rendered at publish time with headless
Chrome (`render_card`) and uploaded next to the page; pages without one fall
back to the site's default card in /static.
"""

from __future__ import annotations

import html
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .store import KIND_LABELS
from .theme import FONTS_HREF

CARD_W, CARD_H = 1200, 630
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
MAX_CARD_BYTES = 2 * 1024 * 1024

_TAG = r"<{0}\b[^>]*class=\"[^\"]*\b{1}\b[^\"]*\"[^>]*>(.*?)</{0}>"
LOWER_H2_RE = re.compile(r'<section class="bc-lower">.*?<h2>(.*?)</h2>(?:\s*<p>(.*?)</p>)?', re.S)
SUB_RE = re.compile(_TAG.format("p", "bc-sub"), re.S)
TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
META_RE = re.compile(r'<meta\s+name="ff:(league|accent)"\s+content="([^"]*)"', re.I)
DESC_RE = re.compile(r'<meta\s+(?:name|property)="(?:og:)?description"', re.I)
HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def text(fragment: str) -> str:
    """Visible text of an HTML fragment, whitespace collapsed."""
    s = re.sub(r"<[^>]+>", "", fragment or "")
    return " ".join(html.unescape(s).replace("‑", "-").split())


def clip(s: str, n: int) -> str:
    if len(s) <= n:
        return s
    cut = s[: n - 1].rsplit(" ", 1)[0].rstrip(",;:&")
    return cut + "…"


def extract(page: str) -> dict:
    """Title, league, accent, headline and lede from a report page."""
    head = page[: 64 * 1024]
    m = TITLE_RE.search(head)
    meta = {k.lower(): html.unescape(v) for k, v in META_RE.findall(head)}
    accent = meta.get("accent", "")
    out = {
        "title": text(m[1]) if m else "",
        "league": meta.get("league", ""),
        "accent": accent if HEX_RE.match(accent) else "#4c9aff",
        "headline": "",
        "lede": "",
    }
    lower = LOWER_H2_RE.search(page)
    if lower:
        out["headline"] = text(lower[1])
        out["lede"] = text(lower[2] or "")
    sub = SUB_RE.search(page)
    if sub and not out["lede"]:
        out["lede"] = text(sub[1])
    return out


def description(info: dict) -> str:
    parts = [p for p in (info.get("headline"), info.get("lede")) if p]
    if not parts:
        return ""
    d = parts[0] if len(parts) == 1 else f"{parts[0].rstrip('.')}. {parts[1]}"
    return clip(d, 200)


def tags(*, title: str, desc: str, url: str, image: str, accent: str = "") -> str:
    """The <head> tags link previews read."""
    e = lambda s: html.escape(s, quote=True)  # noqa: E731
    out = [
        '<meta property="og:type" content="website">',
        '<meta property="og:site_name" content="FF.PMCD.DEV">',
        f'<meta property="og:title" content="{e(title)}">',
        f'<meta property="og:url" content="{e(url)}">',
        f'<meta property="og:image" content="{e(image)}">',
        f'<meta property="og:image:width" content="{CARD_W}">',
        f'<meta property="og:image:height" content="{CARD_H}">',
        '<meta name="twitter:card" content="summary_large_image">',
        f'<meta name="twitter:title" content="{e(title)}">',
        f'<meta name="twitter:image" content="{e(image)}">',
        '<link rel="icon" type="image/png" href="/static/icon.png">',
        '<link rel="apple-touch-icon" href="/static/icon.png">',
    ]
    if desc:
        out[3:3] = [f'<meta property="og:description" content="{e(desc)}">',
                    f'<meta name="description" content="{e(desc)}">']
        out.append(f'<meta name="twitter:description" content="{e(desc)}">')
    if accent and HEX_RE.match(accent):
        out.append(f'<meta name="theme-color" content="{accent}">')
    return "\n".join(out) + "\n"


def inject(page: bytes, head_tags: str) -> bytes:
    """Insert tags before </head>, unless the page already has its own preview tags."""
    lower = page[: 64 * 1024].lower()
    if b'property="og:title"' in lower:
        return page
    i = lower.find(b"</head>")
    if i < 0:
        return page
    if DESC_RE.search(page[:i].decode("utf-8", "replace")):
        # Keep the page's own description; drop ours.
        head_tags = "\n".join(t for t in head_tags.splitlines() if 'name="description"' not in t) + "\n"
    return page[:i] + head_tags.encode("utf-8") + page[i:]


# --- the card -------------------------------------------------------------------

def card_html(*, kind_label: str, league: str, week_line: str, headline: str, accent: str) -> str:
    e = lambda s: html.escape(s, quote=False)  # noqa: E731
    words = kind_label.split(" ")
    # "The Bubble Watch" -> "The <hl>Bubble</hl> Watch", as on the pages.
    if len(words) >= 2:
        mid = 1 if words[0].lower() == "the" else 0
        words[mid] = f'<span class="hl">{e(words[mid])}</span>'
        title = " ".join(w if w.startswith("<span") else e(w) for w in words)
    else:
        title = e(kind_label)
    size = 56 if len(headline) <= 50 else 46 if len(headline) <= 75 else 38
    headline = clip(headline, 130)
    return f"""<!doctype html><html><head><meta charset="utf-8">
<link rel="stylesheet" href="{FONTS_HREF}">
<style>
*{{box-sizing:border-box;margin:0}}
html,body{{width:{CARD_W}px;height:{CARD_H}px;overflow:hidden}}
body{{background:radial-gradient(1200px 600px at 85% -10%,#1b2840 0%,#0a0e16 60%);color:#eef2f8;
  font-family:"Barlow",system-ui,sans-serif;position:relative;--accent:{accent}}}
.stripe{{position:absolute;left:0;top:0;bottom:0;width:22px;background:var(--accent)}}
.wrap{{position:absolute;left:84px;right:84px;top:64px;bottom:60px;display:flex;flex-direction:column}}
.bug{{display:inline-block;align-self:flex-start;background:var(--accent);color:#fff;font:800 26px/1 "Barlow Condensed",sans-serif;
  letter-spacing:.12em;padding:9px 16px;transform:skewX(-10deg)}}
.kicker{{margin-top:34px;font:700 30px/1.1 "Barlow Condensed",sans-serif;letter-spacing:.16em;text-transform:uppercase;color:#b9c3d3}}
h1{{margin-top:10px;font:italic 800 112px/.95 "Barlow Condensed",sans-serif;text-transform:uppercase;letter-spacing:-.005em}}
.hl{{color:var(--accent)}}
.lower{{margin-top:auto;display:flex;align-items:stretch;background:#111826;border-left:10px solid var(--accent)}}
.lower p{{padding:20px 26px;font:700 {size}px/1.12 "Barlow Condensed",sans-serif;letter-spacing:.01em}}
</style></head><body><div class="stripe"></div><div class="wrap">
<div class="bug">FF.PMCD.DEV</div>
<div class="kicker">{e(league)} &middot; {e(week_line)}</div>
<h1>{title}</h1>
{f'<div class="lower"><p>{e(headline)}</p></div>' if headline else ''}
</div></body></html>"""


def chrome_path() -> str | None:
    env = os.environ.get("FF_CHROME")
    if env:
        return env
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        p = shutil.which(name)
        if p:
            return p
    mac = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    return mac if Path(mac).exists() else None


def render_png(page_html: str, width: int = CARD_W, height: int = CARD_H) -> bytes | None:
    """Screenshot an HTML document with headless Chrome. None if Chrome isn't available."""
    chrome = chrome_path()
    if not chrome:
        return None
    with tempfile.TemporaryDirectory(prefix="ff-card-") as tmp:
        src, out = Path(tmp) / "card.html", Path(tmp) / "card.png"
        src.write_text(page_html, encoding="utf-8")
        cmd = [chrome, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
               "--no-default-browser-check", f"--user-data-dir={tmp}/profile",
               f"--window-size={width},{height}", "--virtual-time-budget=4000",
               f"--screenshot={out}", src.as_uri()]
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=60)
        except (subprocess.SubprocessError, OSError):
            return None
        data = out.read_bytes() if out.exists() else b""
    return data if data.startswith(PNG_MAGIC) else None


def render_card(page: str, kind: str, season: int, week: int) -> bytes | None:
    info = extract(page)
    label = KIND_LABELS.get(kind, kind.replace("-", " ").title())
    return render_png(card_html(
        kind_label=label,
        league=info["league"] or "Fantasy Football",
        week_line=f"{season} · Week {week}" if week else str(season),
        headline=info["headline"],
        accent=info["accent"],
    ))
