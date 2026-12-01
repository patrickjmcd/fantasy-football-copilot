"""HTTP server for the weekly fantasy pages (The Morning Line, Roster Malpractice).

Reads are public; writes need `Authorization: Bearer $FF_WEB_TOKEN`.

    GET    /                                     index of every league and edition
    GET    /<league>/                            that league's editions and archive
    GET    /<league>/<kind>/                     newest page (stable link to share)
    GET    /<league>/<kind>/<season>/<week>/     a specific week
    GET    /api/pages                            JSON list of all pages
    PUT    /api/pages/<league>/<kind>/<season>/<week>   upload HTML (body)
    DELETE /api/pages/<league>/<kind>/<season>/<week>
    GET    /healthz

Stdlib only, so the container needs nothing beyond Python.
"""

from __future__ import annotations

import hmac
import html
import json
import logging
import os
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

from .store import KIND_LABELS, MAX_PAGE_BYTES, InvalidKey, Page, PageKey, PageStore

log = logging.getLogger("fantasy_web")

COMMON_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    # League pages name real people; keep them out of search engines.
    "X-Robots-Tag": "noindex, nofollow",
    "Content-Security-Policy": "frame-ancestors 'self'",
}


class Handler(BaseHTTPRequestHandler):
    server_version = "fantasy-web"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    # Set by make_server().
    store: PageStore
    token: str | None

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
        self._html(HTTPStatus.NOT_FOUND, _layout("Not found", "<p>No page here.</p>"
                                                 '<p><a href="/">Back to the index</a></p>'))

    def _segments(self) -> list[str]:
        path = urlsplit(self.path).path
        return [unquote(s) for s in path.split("/") if s]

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
            if seg == ["api", "pages"]:
                return self._json(HTTPStatus.OK, [_page_json(p) for p in self.store.list()])
            if not seg:
                return self._html(HTTPStatus.OK, render_index(self.store.list()))
            if seg[0] == "api":
                return self._not_found()
            if len(seg) == 1:
                pages = self.store.list(league=seg[0])
                return self._html(HTTPStatus.OK, render_league(seg[0], pages)) if pages \
                    else self._not_found()
            if len(seg) == 2:
                latest = self.store.latest(seg[0], seg[1])
                if latest is None:
                    return self._not_found()
                body = self.store.get(latest.key)
                return self._html(HTTPStatus.OK, body) if body is not None else self._not_found()
            if len(seg) == 4:
                key = PageKey.parse(*seg)
                body = self.store.get(key)
                # Past weeks rarely change; let browsers keep them briefly.
                return self._html(HTTPStatus.OK, body, cache="public, max-age=300") \
                    if body is not None else self._not_found()
        except InvalidKey:
            pass
        self._not_found()

    # --- writes -----------------------------------------------------------

    def _write_key(self) -> PageKey | None:
        seg = self._segments()
        if len(seg) != 6 or seg[:2] != ["api", "pages"]:
            self._json(HTTPStatus.NOT_FOUND, {"error": "use /api/pages/<league>/<kind>/<season>/<week>"})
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
        key = self._write_key()
        if key is None:
            return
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


def _layout(title: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>{_esc(title)}</title>
<style>
  :root {{ color-scheme: light dark; --bg:#f4f1ea; --fg:#1d1b18; --muted:#6b655c; --rule:#cfc7b8; --accent:#a3361f; }}
  @media (prefers-color-scheme: dark) {{ :root {{ --bg:#16140f; --fg:#ece6da; --muted:#9a9284; --rule:#3a352c; --accent:#e0714f; }} }}
  * {{ box-sizing: border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--fg); font:16px/1.5 Georgia, "Source Serif 4", serif; }}
  main {{ max-width: 760px; margin: 0 auto; padding: 32px 20px 64px; }}
  h1 {{ font-size: 2rem; letter-spacing: .02em; margin: 0 0 4px; }}
  h2 {{ font-size: 1.25rem; margin: 32px 0 8px; border-bottom: 2px solid var(--fg); padding-bottom: 4px; }}
  .sub {{ color: var(--muted); margin: 0 0 24px; font-family: ui-monospace, "JetBrains Mono", monospace; font-size: .8rem; text-transform: uppercase; letter-spacing: .08em; }}
  a {{ color: var(--accent); }}
  ul {{ list-style: none; padding: 0; margin: 0; }}
  li {{ padding: 10px 0; border-bottom: 1px solid var(--rule); display: flex; gap: 12px; justify-content: space-between; align-items: baseline; flex-wrap: wrap; }}
  .meta {{ color: var(--muted); font-family: ui-monospace, "JetBrains Mono", monospace; font-size: .75rem; white-space: nowrap; }}
  .kind {{ font-family: ui-monospace, "JetBrains Mono", monospace; font-size: .7rem; text-transform: uppercase; letter-spacing: .08em; color: var(--muted); display:block; }}
  details {{ margin-top: 12px; }}
  summary {{ cursor: pointer; color: var(--muted); font-size: .9rem; }}
</style>
</head>
<body><main>
{body}
</main></body>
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


def _league_section(league: str, kinds: dict[str, list[Page]], heading: bool) -> str:
    parts = []
    if heading:
        parts.append(f'<h2><a href="/{_esc(league)}/">{_esc(league)}</a></h2>')
    parts.append("<ul>")
    for kind in sorted(kinds, key=_kind_order):
        latest = kinds[kind][0]
        parts.append(
            f'<li><span><span class="kind">{_esc(_kind_label(kind))} · latest</span>'
            f'<a href="{_esc(latest.key.latest_path)}">{_esc(latest.title)}</a></span>'
            f'<span class="meta">{latest.key.season} wk {latest.key.week}</span></li>'
        )
    parts.append("</ul>")
    return "\n".join(parts)


def render_index(pages: list[Page]) -> str:
    grouped = _group(pages)
    if not grouped:
        body = "<h1>Fantasy Pages</h1><p class=\"sub\">Nothing published yet.</p>"
    else:
        body = "<h1>Fantasy Pages</h1><p class=\"sub\">Weekly previews and recaps</p>" + "\n".join(
            _league_section(league, kinds, heading=True) for league, kinds in grouped.items()
        )
    return _layout("Fantasy Pages", body)


def render_league(league: str, pages: list[Page]) -> str:
    kinds = _group(pages).get(league, {})
    parts = [
        f"<h1>{_esc(league)}</h1>",
        '<p class="sub"><a href="/">All leagues</a></p>',
        _league_section(league, kinds, heading=False),
    ]
    for kind in sorted(kinds, key=_kind_order):
        parts.append(f"<h2>{_esc(_kind_label(kind))} archive</h2><ul>")
        for p in kinds[kind]:
            parts.append(
                f'<li><a href="{_esc(p.key.archive_path)}">{_esc(p.title)}</a>'
                f'<span class="meta">{p.key.season} wk {p.key.week} · '
                f'updated {p.updated:%Y-%m-%d}</span></li>'
            )
        parts.append("</ul>")
    return _layout(f"{league} — Fantasy Pages", "\n".join(parts))


# --- entry point -------------------------------------------------------------

def make_server(host: str, port: int, data_dir: str, token: str | None) -> ThreadingHTTPServer:
    store = PageStore(data_dir)
    handler = type("BoundHandler", (Handler,), {"store": store, "token": token or None})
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
