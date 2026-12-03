"""HTTP server for the weekly fantasy pages (The Morning Line, Roster Malpractice,
The Bubble Watch).

Reads are public; writes need `Authorization: Bearer $FF_WEB_TOKEN`.

    GET    /                                     index of every league and edition
    GET    /<league>/                            that league's editions and archive
    GET    /<league>/<kind>/                     newest page (stable link to share)
    GET    /<league>/<kind>/<season>/<week>/     a specific week
    GET    /<league>/<kind>/<season>/<week>.png  that week's share card (link previews)
    GET    /static/<file>.css|.png               the shared theme (ff.css), default card, icon
    GET    /api/pages                            JSON list of all pages
    PUT    /api/pages/<league>/<kind>/<season>/<week>   upload HTML (body)
    PUT    /api/cards/<league>/<kind>/<season>/<week>   upload its share card (PNG body)
    DELETE /api/pages/<league>/<kind>/<season>/<week>   (removes the card too)

Pages are served with Open Graph tags added (title, description, share card),
so links unfurl in iMessage, Teams, Slack and the like.
    GET    /healthz
    GET    /metrics                              traffic counters for Prometheus (in-cluster only)

Stdlib only, so the container needs nothing beyond Python.
"""

from __future__ import annotations

import hmac
import html
import json
import logging
import os
import re
import sys
from http import HTTPStatus
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

from . import og
from .metrics import Metrics
from .store import KIND_LABELS, MAX_PAGE_BYTES, InvalidKey, Page, PageKey, PageStore
from .theme import FONTS_HREF

log = logging.getLogger("fantasy_web")

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_RE = re.compile(r"^[a-z0-9][a-z0-9-]*\.(css|png)$")
STATIC_TYPES = {"css": "text/css; charset=utf-8", "png": "image/png"}
DEFAULT_CARD = "/static/og-card.png"
CARD_RE = re.compile(r"^(\d{1,2})\.png$")
# Bump when ff.css changes so browsers drop their cached copy.
CSS_VERSION = "2"
CSS_HREF = f"/static/ff.css?v={CSS_VERSION}"
DEFAULT_ACCENT = "#4c9aff"

COMMON_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    # League pages name real people; keep them out of search engines.
    "X-Robots-Tag": "noindex, nofollow",
    "Content-Security-Policy": "frame-ancestors 'self'",
    "Strict-Transport-Security": "max-age=31536000",
}


class Handler(BaseHTTPRequestHandler):
    server_version = "fantasy-web"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    # Set by make_server().
    store: PageStore
    token: str | None
    metrics: Metrics

    # --- plumbing ---------------------------------------------------------

    def log_message(self, fmt: str, *args) -> None:  # noqa: D401 - stdlib signature
        log.info("%s %s", self.address_string(), fmt % args)

    def address_string(self) -> str:
        fwd = self.headers.get("X-Forwarded-For") if hasattr(self, "headers") else None
        return fwd.split(",")[0].strip() if fwd else self.client_address[0]

    def _send(
        self,
        status: int,
        body: bytes,
        content_type: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        for k, v in COMMON_HEADERS.items():
            self.send_header(k, v)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _html(self, status: int, body: str | bytes, cache: str = "no-cache") -> None:
        data = body.encode("utf-8") if isinstance(body, str) else body
        self._send(status, data, "text/html; charset=utf-8", {"Cache-Control": cache})

    def _json(self, status: int, obj: object) -> None:
        data = (json.dumps(obj, indent=2) + "\n").encode("utf-8")
        self._send(status, data, "application/json", {"Cache-Control": "no-store"})

    def _text(self, status: int, text: str) -> None:
        self._send(status, (text + "\n").encode("utf-8"), "text/plain; charset=utf-8",
                   {"Cache-Control": "no-store"})

    def _not_found(self) -> None:
        self._html(HTTPStatus.NOT_FOUND, _layout(
            "Not found",
            '<header class="bc-hero"><p class="bc-kicker">404</p><h1 class="bc-title">Flag on the play</h1>'
            '<p class="bc-sub">No page here. <a href="/">Back to the studio</a>.</p></header>'))

    def _segments(self) -> list[str]:
        path = urlsplit(self.path).path
        return [unquote(s) for s in path.split("/") if s]

    def _via_cloudflare(self) -> bool:
        """True for requests that came in from the internet (Cloudflare Tunnel).

        Cloudflare sets Cf-Connecting-Ip on every request it forwards and the pod
        has no other public way in, so its absence means the LAN or the cluster.
        """
        return bool(self.headers.get("Cf-Connecting-Ip"))

    def _authorized(self) -> bool:
        if not self.token:
            return False
        auth = self.headers.get("Authorization", "")
        scheme, _, given = auth.partition(" ")
        if scheme.lower() != "bearer" or not given:
            return False
        return hmac.compare_digest(given.strip().encode(), self.token.encode())

    # --- reads ------------------------------------------------------------

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        seg = self._segments()
        try:
            if seg == ["healthz"]:
                return self._text(HTTPStatus.OK, "ok")
            if seg == ["robots.txt"]:
                return self._text(HTTPStatus.OK, "User-agent: *\nDisallow: /")
            if seg == ["favicon.ico"]:
                return self._static("icon.png")
            if seg == ["metrics"]:
                return self._metrics()
            if len(seg) == 2 and seg[0] == "static":
                return self._static(seg[1])
            if seg == ["api", "pages"]:
                # The full list would name every league: LAN or token only.
                if self._via_cloudflare() and not self._authorized():
                    return self._json(HTTPStatus.UNAUTHORIZED, {"error": "bearer token required"})
                return self._json(HTTPStatus.OK, [_page_json(p) for p in self.store.list()])
            if not seg:
                self._count_site("home")
                # Public visitors don't get the league list: leagues are reached by
                # the links shared in each league. The LAN host shows everything.
                pages = [] if self._via_cloudflare() else self.store.list()
                return self._html(HTTPStatus.OK, render_index(pages, self._base(), public=self._via_cloudflare()))
            if seg[0] == "api":
                return self._not_found()
            if len(seg) == 1:
                pages = self.store.list(league=seg[0])
                if not pages:
                    return self._not_found()
                self._count_site("league", seg[0])
                return self._html(HTTPStatus.OK, render_league(seg[0], pages, self._base()))
            if len(seg) == 2:
                latest = self.store.latest(seg[0], seg[1])
                if latest is None:
                    return self._not_found()
                body = self.store.get(latest.key)
                if body is None:
                    return self._not_found()
                self._count_page(latest.key, "latest")
                return self._html(HTTPStatus.OK, self._with_preview(body, latest.key, latest.key.latest_path))
            if len(seg) == 4 and CARD_RE.match(seg[3]):
                key = PageKey.parse(*seg[:3], CARD_RE.match(seg[3])[1])
                png = self.store.get_card(key)
                return self._send(HTTPStatus.OK, png, "image/png", {"Cache-Control": "public, max-age=86400"}) \
                    if png is not None else self._not_found()
            if len(seg) == 4:
                key = PageKey.parse(*seg)
                body = self.store.get(key)
                if body is None:
                    return self._not_found()
                self._count_page(key, "archive")
                # Past weeks rarely change; let browsers keep them briefly.
                return self._html(HTTPStatus.OK, self._with_preview(body, key, key.archive_path),
                                  cache="public, max-age=300")
        except InvalidKey:
            pass
        self._not_found()

    def _static(self, name: str) -> None:
        path = STATIC_DIR / name
        m = STATIC_RE.match(name)
        if not m or not path.is_file():
            return self._not_found()
        self._send(HTTPStatus.OK, path.read_bytes(), STATIC_TYPES[m[1]],
                   {"Cache-Control": "public, max-age=86400"})

    # --- traffic counters -------------------------------------------------

    def _count_page(self, key: PageKey, link: str) -> None:
        if self.command == "GET":
            self.metrics.page(self.headers.get("User-Agent", ""), key.league, key.kind, key.season, key.week, link)

    def _count_site(self, page: str, league: str = "") -> None:
        if self.command == "GET":
            self.metrics.site(self.headers.get("User-Agent", ""), page, league)

    def _metrics(self) -> None:
        # Only Prometheus, in the cluster: anything through Cloudflare or a
        # proxy carries one of these, and gets the public 404.
        if any(self.headers.get(h) for h in ("Cf-Connecting-Ip", "X-Forwarded-For", "X-Real-Ip")):
            return self._not_found()
        self._send(HTTPStatus.OK, self.metrics.render().encode(), "text/plain; version=0.0.4; charset=utf-8",
                   {"Cache-Control": "no-store"})

    def _base(self) -> str:
        """Absolute origin for link-preview URLs (previews need absolute ones)."""
        env = os.environ.get("PUBLIC_URL")
        if env:
            return env.rstrip("/")
        host = self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or "ff.pmcd.dev"
        # Behind Cloudflare and the ingress the hop to us is plain http, but the
        # public site is https-only, and previews won't load http images.
        local = host.split(":")[0] in ("localhost", "127.0.0.1", "[::1]")
        return f"{'http' if local else 'https'}://{host}"

    def _with_preview(self, body: bytes, key: PageKey, path: str) -> bytes:
        """The page with Open Graph tags added: its own card if it has one, else the default."""
        base = self._base()
        info = og.extract(body[:256 * 1024].decode("utf-8", "replace"))
        version = self.store.card_version(key)
        image = (f"{base}{key.archive_path.rstrip('/')}.png?v={version}" if version
                 else f"{base}{DEFAULT_CARD}")
        return og.inject(body, og.tags(title=info["title"] or _kind_label(key.kind), desc=og.description(info),
                                       url=base + path, image=image, accent=info["accent"]))

    # --- writes -----------------------------------------------------------

    def _write_key(self, kinds: tuple[str, ...] = ("pages",)) -> PageKey | None:
        seg = self._segments()
        if len(seg) != 6 or seg[0] != "api" or seg[1] not in kinds:
            self._json(HTTPStatus.NOT_FOUND, {"error": "use /api/pages/<league>/<kind>/<season>/<week>"
                                                       " (or /api/cards/... to PUT a share card)"})
            return None
        if self._via_cloudflare():
            # Uploads only from the LAN (ff.x.pmcd.io): a leaked token is useless
            # from the internet.
            self._json(HTTPStatus.FORBIDDEN, {"error": "uploads are LAN-only; publish to the internal host"})
            return None
        if not self._authorized():
            self._json(HTTPStatus.UNAUTHORIZED if self.token else HTTPStatus.FORBIDDEN,
                       {"error": "missing or wrong bearer token" if self.token
                        else "uploads are disabled (FF_WEB_TOKEN is not set)"})
            return None
        try:
            return PageKey.parse(*seg[2:])
        except InvalidKey as e:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(e)})
            return None

    def do_PUT(self) -> None:
        key = self._write_key(("pages", "cards"))
        if key is None:
            return
        if self._segments()[1] == "cards":
            return self._put_card(key)
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self._json(HTTPStatus.LENGTH_REQUIRED, {"error": "Content-Length required"})
        if length <= 0:
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "empty body"})
        if length > MAX_PAGE_BYTES:
            self.close_connection = True
            return self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                              {"error": f"max {MAX_PAGE_BYTES} bytes"})
        body = self.rfile.read(length)
        try:
            created = self.store.put(key, body)
        except UnicodeDecodeError:
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "body must be UTF-8 HTML"})
        latest = self.store.latest(key.league, key.kind)
        self._json(HTTPStatus.CREATED if created else HTTPStatus.OK, {
            "path": key.archive_path,
            "latest_path": key.latest_path,
            "is_latest": latest is not None and latest.key == key,
            "bytes": len(body),
        })

    def _put_card(self, key: PageKey) -> None:
        if self.store.get(key) is None:
            return self._json(HTTPStatus.NOT_FOUND, {"error": "upload the page first"})
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self._json(HTTPStatus.LENGTH_REQUIRED, {"error": "Content-Length required"})
        if not 0 < length <= og.MAX_CARD_BYTES:
            self.close_connection = True
            return self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE if length > 0 else HTTPStatus.BAD_REQUEST,
                              {"error": f"PNG body of 1-{og.MAX_CARD_BYTES} bytes required"})
        body = self.rfile.read(length)
        if not body.startswith(og.PNG_MAGIC):
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "body must be a PNG"})
        self.store.put_card(key, body)
        self._json(HTTPStatus.OK, {"card": key.archive_path.rstrip("/") + ".png", "bytes": len(body)})

    def do_DELETE(self) -> None:
        key = self._write_key()
        if key is None:
            return
        if self.store.delete(key):
            self._json(HTTPStatus.OK, {"deleted": key.archive_path})
        else:
            self._json(HTTPStatus.NOT_FOUND, {"error": "no such page"})


# --- rendering ---------------------------------------------------------------

def _page_json(p: Page) -> dict:
    return {
        "league": p.key.league,
        "kind": p.key.kind,
        "season": p.key.season,
        "week": p.key.week,
        "title": p.title,
        "path": p.key.archive_path,
        "latest_path": p.key.latest_path,
        "updated": p.updated.isoformat(),
        "bytes": p.size,
    }


def _esc(s: object) -> str:
    return html.escape(str(s), quote=True)


def _layout(title: str, body: str, accent: str = DEFAULT_ACCENT, crumb: str = "",
            base: str = "", path: str = "/", desc: str = "") -> str:
    crumb_html = f'<span class="bc-crumb">{crumb}</span>' if crumb else ""
    preview = og.tags(title=title, desc=desc, url=base + path, image=base + DEFAULT_CARD, accent=accent) \
        if base else ""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>{_esc(title)}</title>
{preview}<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="{FONTS_HREF}">
<link rel="stylesheet" href="{CSS_HREF}">
</head>
<body style="--accent:{_esc(accent)}">
<div class="bc-wrap">
<nav class="bc-top"><a class="bc-bug" href="/">FF.PMCD.DEV</a>{crumb_html}</nav>
{body}
<footer class="bc-foot">League pages for the managers who are in them. Not indexed by search engines.</footer>
</div>
</body>
</html>
"""


def _kind_label(kind: str) -> str:
    return KIND_LABELS.get(kind, kind.replace("-", " ").title())


def _group(pages: list[Page]) -> dict[str, dict[str, list[Page]]]:
    out: dict[str, dict[str, list[Page]]] = {}
    for p in pages:
        out.setdefault(p.key.league, {}).setdefault(p.key.kind, []).append(p)
    return out


def _kind_order(kind: str) -> tuple[int, str]:
    order = list(KIND_LABELS)
    return (order.index(kind) if kind in order else len(order), kind)


def _league_info(kinds: dict[str, list[Page]], league: str) -> tuple[str, str]:
    """(display name, accent) from the league's newest pages that say."""
    newest = sorted((p for ps in kinds.values() for p in ps), key=lambda p: p.updated, reverse=True)
    name = next((p.league_name for p in newest if p.league_name), None)
    accent = next((p.accent for p in newest if p.accent), None)
    return name or league.replace("-", " ").title(), accent or DEFAULT_ACCENT


def _league_card(league: str, kinds: dict[str, list[Page]], heading: bool = True) -> str:
    name, accent = _league_info(kinds, league)
    weeks = sum(len(v) for v in kinds.values())
    rows = []
    for kind in sorted(kinds, key=_kind_order):
        latest = kinds[kind][0]
        rows.append(
            f'<li><a href="{_esc(latest.key.latest_path)}"><span class="k">{_esc(_kind_label(kind))}</span>'
            f'<span class="w">{latest.key.season} &middot; Wk {latest.key.week}</span>'
            f'<span class="go" aria-hidden="true">&rsaquo;</span></a></li>'
        )
    head = (f'<a href="/{_esc(league)}/"><h2>{_esc(name)}</h2></a>' if heading else f"<h2>{_esc(name)}</h2>")
    return (
        f'<section class="bc-league" style="--accent:{_esc(accent)}">'
        f'<div class="head">{head}<div class="sub">{len(kinds)} report{"s" if len(kinds) != 1 else ""}'
        f' &middot; {weeks} editions</div></div>'
        f'<ul>{"".join(rows)}</ul></section>'
    )


def render_index(pages: list[Page], base: str = "", public: bool = False) -> str:
    grouped = _group(pages)
    hero = ('<header class="bc-hero"><p class="bc-kicker">Fantasy Football</p>'
            '<h1 class="bc-title">The <span class="hl">Studio</span></h1>'
            '<p class="bc-sub">Weekly previews, recaps and playoff odds for every league. '
            'The top link in each league is always the newest edition.</p></header>')
    if public:
        hero = hero.replace("for every league. The top link in each league is always the newest edition.",
                            "for a few private leagues. Use the link from your league.")
        return _layout("Fantasy Pages", hero, base=base, desc="Weekly previews, recaps and playoff odds.")
    if not grouped:
        return _layout("Fantasy Pages", hero + "<p>Nothing published yet.</p>")
    cards = "".join(_league_card(league, kinds) for league, kinds in grouped.items())
    return _layout("Fantasy Pages", f'{hero}<div class="bc-leagues">{cards}</div>', base=base,
                   desc="Weekly previews, recaps and playoff odds for every league.")


def render_league(league: str, pages: list[Page], base: str = "") -> str:
    kinds = _group(pages).get(league, {})
    name, accent = _league_info(kinds, league)
    parts = [
        f'<header class="bc-hero"><p class="bc-kicker">League</p><h1 class="bc-title">{_esc(name)}</h1></header>',
        '<div class="bc-section"><h2>Latest</h2></div>',
        f'<div class="bc-leagues">{_league_card(league, kinds, heading=False)}</div>',
    ]
    for kind in sorted(kinds, key=_kind_order):
        parts.append(f'<div class="bc-section"><h2>{_esc(_kind_label(kind))}</h2>'
                     f'<span class="note">{len(kinds[kind])} editions</span></div><ul class="bc-list">')
        for p in kinds[kind]:
            parts.append(
                f'<li><span class="wk">Wk {p.key.week}</span>'
                f'<a href="{_esc(p.key.archive_path)}">{_esc(p.title)}</a>'
                f'<span class="meta">{p.key.season} &middot; updated {p.updated:%b %-d}</span></li>'
            )
        parts.append("</ul>")
    return _layout(f"{name} — Fantasy Pages", "\n".join(parts), accent, crumb=_esc(name), base=base,
                   path=f"/{league}/", desc=f"Previews, recaps and playoff odds for {name}.")


# --- entry point -------------------------------------------------------------

def make_server(host: str, port: int, data_dir: str, token: str | None) -> ThreadingHTTPServer:
    store = PageStore(data_dir)
    handler = type("BoundHandler", (Handler,), {"store": store, "token": token or None, "metrics": Metrics()})
    srv = ThreadingHTTPServer((host, port), handler)
    srv.daemon_threads = True
    return srv


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stdout,
    )
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8080"))
    data_dir = os.environ.get("DATA_DIR", "./site-data")
    token = os.environ.get("FF_WEB_TOKEN") or None
    if not token:
        log.warning("FF_WEB_TOKEN is not set: the site is read-only")
    srv = make_server(host, port, data_dir, token)
    log.info("serving %s on http://%s:%d", data_dir, host, port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
