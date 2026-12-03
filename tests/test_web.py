"""Tests for the fantasy pages web server (no network beyond localhost)."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest

from fantasy_web import og
from fantasy_web.publish import main as publish_main
from fantasy_web.server import make_server
from fantasy_web.store import InvalidKey, PageKey, PageStore

TOKEN = "test-token"


@pytest.fixture
def server(tmp_path):
    srv = make_server("127.0.0.1", 0, str(tmp_path), TOKEN)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", tmp_path
    srv.shutdown()
    srv.server_close()


def req(url, method="GET", data=None, token=TOKEN):
    r = urllib.request.Request(url, data=data, method=method)
    if token:
        r.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(r) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def page(title):
    return f"<!doctype html><html><head><title>{title}</title></head><body>{title}</body></html>".encode()


def test_key_validation():
    assert PageKey.parse("espn", "preview", "2026", "13").filename == "2026-w13.html"
    for bad in [("ESPN", "preview", 2026, 1), ("../x", "preview", 2026, 1),
                ("espn", "preview", 1999, 1), ("espn", "preview", 2026, 26),
                ("espn", "pre/view", 2026, 1), ("espn", "preview", "x", 1)]:
        with pytest.raises(InvalidKey):
            PageKey.parse(*bad)


def test_store_latest_and_titles(tmp_path):
    store = PageStore(tmp_path)
    store.put(PageKey.parse("espn", "recap", 2026, 12), page("Week 12 &amp; Recap"))
    store.put(PageKey.parse("espn", "recap", 2026, 3), page("Week 3"))
    store.put(PageKey.parse("espn", "recap", 2025, 17), page("Old"))
    latest = store.latest("espn", "recap")
    assert latest.key.week == 12 and latest.title == "Week 12 & Recap"
    assert [p.key.week for p in store.list("espn", "recap")] == [12, 3, 17]
    with pytest.raises(UnicodeDecodeError):
        store.put(PageKey.parse("espn", "recap", 2026, 1), b"\xff\xfe")


def test_upload_and_read(server):
    base, _ = server
    status, body, _ = req(f"{base}/api/pages/espn/preview/2026/12", "PUT", page("W12"))
    assert status == 201 and json.loads(body)["is_latest"]
    status, _, _ = req(f"{base}/api/pages/espn/preview/2026/12", "PUT", page("W12 v2"))
    assert status == 200
    req(f"{base}/api/pages/espn/preview/2026/13", "PUT", page("W13"))

    status, body, headers = req(f"{base}/espn/preview/", token=None)
    assert status == 200 and b"W13" in body
    assert headers["Content-Type"].startswith("text/html")
    assert "noindex" in headers["X-Robots-Tag"]
    status, body, _ = req(f"{base}/espn/preview/2026/12/", token=None)
    assert status == 200 and b"W12 v2" in body
    status, body, _ = req(f"{base}/espn/preview", token=None)  # no trailing slash
    assert status == 200 and b"W13" in body

    status, body, _ = req(f"{base}/", token=None)
    assert status == 200 and b"/espn/preview/" in body and b"Wk 13" in body
    status, body, _ = req(f"{base}/espn/", token=None)
    assert status == 200 and b"/espn/preview/2026/12/" in body
    status, body, _ = req(f"{base}/api/pages", token=None)
    assert [p["week"] for p in json.loads(body)] == [13, 12]

    status, _, _ = req(f"{base}/api/pages/espn/preview/2026/13", "DELETE")
    assert status == 200
    status, body, _ = req(f"{base}/espn/preview/", token=None)
    assert b"W12 v2" in body


def test_writes_need_token(server):
    base, root = server
    url = f"{base}/api/pages/espn/preview/2026/1"
    assert req(url, "PUT", page("x"), token=None)[0] == 401
    assert req(url, "PUT", page("x"), token="wrong")[0] == 401
    assert req(url, "DELETE", token=None)[0] == 401
    assert not any(root.rglob("*.html"))


def test_bad_paths(server):
    base, _ = server
    assert req(f"{base}/api/pages/ESPN/preview/2026/1", "PUT", page("x"))[0] == 400
    assert req(f"{base}/api/pages/espn/preview/2026/99", "PUT", page("x"))[0] == 400
    assert req(f"{base}/api/pages/espn/preview", "PUT", page("x"))[0] == 404
    assert req(f"{base}/nope/", token=None)[0] == 404
    assert req(f"{base}/espn/preview/", token=None)[0] == 404
    assert req(f"{base}/%2e%2e/%2e%2e/2026/1/", token=None)[0] == 404
    assert req(f"{base}/healthz", token=None)[0] == 200


def test_read_only_without_token(tmp_path):
    srv = make_server("127.0.0.1", 0, str(tmp_path), None)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/api/pages/espn/preview/2026/1"
        assert req(url, "PUT", page("x"), token="anything")[0] == 403
    finally:
        srv.shutdown()
        srv.server_close()


def test_publish_cli(server, tmp_path, monkeypatch, capsys):
    base, _ = server
    f = tmp_path / "p.html"
    f.write_bytes(page("CLI"))
    monkeypatch.setenv("FF_WEB_TOKEN", TOKEN)
    monkeypatch.setattr(og, "render_png", lambda *a, **k: FAKE_PNG)
    args = ["--url", base, "--league", "yahoo1", "--kind", "recap", "--season", "2026", "--week", "5"]
    assert publish_main([str(f), *args]) == 0
    out = capsys.readouterr().out
    assert f"{base}/yahoo1/recap/" in out and f"card:   {base}/yahoo1/recap/2026/5.png" in out
    assert req(f"{base}/yahoo1/recap/2026/5.png", token=None)[1] == FAKE_PNG
    assert b"CLI" in req(f"{base}/yahoo1/recap/", token=None)[1]
    assert publish_main(["--delete", *args]) == 0
    monkeypatch.setenv("FF_WEB_TOKEN", "wrong")
    assert publish_main([str(f), *args]) == 1


def test_static_css_and_meta(server):
    base, _ = server
    status, body, headers = req(f"{base}/static/ff.css?v=1", token=None)
    assert status == 200 and headers["Content-Type"].startswith("text/css") and b".bc-table" in body
    assert req(f"{base}/static/../store.py", token=None)[0] == 404
    assert req(f"{base}/static/nope.css", token=None)[0] == 404
    page_meta = (b'<!doctype html><html><head><title>W1</title>'
                 b'<meta name="ff:league" content="FH Fall 08&#39;">'
                 b'<meta name="ff:accent" content="#E4572E"></head><body></body></html>')
    req(f"{base}/api/pages/fh/playoffs/2026/11", "PUT", page_meta)
    legacy = b"<html><head><title>Old</title><style>:root{--accent: #b23a20;}</style></head></html>"
    req(f"{base}/api/pages/old-league/recap/2026/1", "PUT", legacy)
    status, body, _ = req(f"{base}/", token=None)
    assert b"FH Fall 08&#x27;" in body and b"--accent:#e4572e" in body
    assert b"--accent:#b23a20" in body and b"Old League" in body
    status, body, _ = req(f"{base}/fh/", token=None)
    assert status == 200 and b"The Bubble Watch" in body and CSS_MARK in body


CSS_MARK = b"/static/ff.css?v="


FAKE_PNG = og.PNG_MAGIC + b"card"
REPORT = (b'<!doctype html><html><head><meta charset="utf-8">'
          b'<meta name="ff:league" content="FH Fall 08&#39;"><meta name="ff:accent" content="#e4572e">'
          b'<title>The Bubble Watch: FH Fall 08&#39;</title></head><body>'
          b'<section class="bc-lower"><div class="tab">Two chairs</div><div class="body">'
          b'<h2>Gibb 67% &middot; Tets 31%</h2><p>The race is for spot 6.</p></div></section></body></html>')


def test_link_preview_tags_and_cards(server):
    base, _ = server
    url = f"{base}/api/pages/fh/playoffs/2026/12"
    assert req(f"{base}/api/cards/fh/playoffs/2026/12", "PUT", FAKE_PNG)[0] == 404  # page first
    req(url, "PUT", REPORT)
    body = req(f"{base}/fh/playoffs/", token=None)[1].decode()
    assert '<meta property="og:title" content="The Bubble Watch: FH Fall 08&#x27;">' in body
    assert '<meta property="og:description" content="Gibb 67% · Tets 31%. The race is for spot 6.">' in body
    assert f'<meta property="og:url" content="{base}/fh/playoffs/">' in body
    assert f'<meta property="og:image" content="{base}/static/og-card.png">' in body
    assert body.count('property="og:title"') == 1 and body.index("og:title") < body.index("</head>")

    assert req(f"{base}/api/cards/fh/playoffs/2026/12", "PUT", b"GIF89a")[0] == 400
    assert req(f"{base}/api/cards/fh/playoffs/2026/12", "PUT", FAKE_PNG, token="nope")[0] == 401
    status, raw, _ = req(f"{base}/api/cards/fh/playoffs/2026/12", "PUT", FAKE_PNG)
    assert status == 200 and json.loads(raw)["card"] == "/fh/playoffs/2026/12.png"
    body = req(f"{base}/fh/playoffs/2026/12/", token=None)[1].decode()
    assert f'<meta property="og:image" content="{base}/fh/playoffs/2026/12.png?v=' in body
    assert f'<meta property="og:url" content="{base}/fh/playoffs/2026/12/">' in body
    status, png, headers = req(f"{base}/fh/playoffs/2026/12.png", token=None)
    assert status == 200 and png == FAKE_PNG and headers["Content-Type"] == "image/png"

    req(url, "DELETE")
    assert req(f"{base}/fh/playoffs/2026/12.png", token=None)[0] == 404


def test_preview_tags_on_site_pages_and_icons(server):
    base, _ = server
    req(f"{base}/api/pages/fh/recap/2026/1", "PUT", page("W1"))
    for path in ("/", "/fh/"):
        body = req(base + path, token=None)[1].decode()
        assert f'<meta property="og:image" content="{base}/static/og-card.png">' in body
        assert f'<meta property="og:url" content="{base}{path}">' in body
    for path in ("/static/og-card.png", "/static/icon.png", "/favicon.ico"):
        status, data, headers = req(base + path, token=None)
        assert status == 200 and data.startswith(og.PNG_MAGIC) and headers["Content-Type"] == "image/png"


def test_inject_keeps_existing_preview_tags():
    own = b'<html><head><meta property="og:title" content="Mine"></head></html>'
    assert og.inject(own, og.tags(title="x", desc="", url="u", image="i")) == own
    assert og.inject(b"<p>no head</p>", "<meta>") == b"<p>no head</p>"


SAFARI = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"


def get_as(url, ua, headers=None):
    r = urllib.request.Request(url, headers={"User-Agent": ua, **(headers or {})})
    try:
        with urllib.request.urlopen(r) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_traffic_metrics(server):
    base, _ = server
    req(f"{base}/api/pages/fh/recap/2026/12", "PUT", page("W12"))
    get_as(f"{base}/fh/recap/", SAFARI)
    get_as(f"{base}/fh/recap/", SAFARI)
    get_as(f"{base}/fh/recap/2026/12/", SAFARI)
    get_as(f"{base}/fh/recap/", "facebookexternalhit/1.1 Facebot Twitterbot/1.0")
    get_as(f"{base}/fh/recap/", "Mozilla/5.0 (Windows NT 6.1; WOW64) SkypeUriPreview Preview/0.5")
    get_as(f"{base}/fh/recap/", "Mozilla/5.0 (compatible; Googlebot/2.1)")
    get_as(f"{base}/fh/", SAFARI)
    get_as(f"{base}/", SAFARI)
    get_as(f"{base}/healthz", SAFARI)
    get_as(f"{base}/nope/recap/", SAFARI)  # 404s aren't views
    status, text = get_as(f"{base}/metrics", "Prometheus/3.0")
    assert status == 200
    assert 'ff_page_views_total{league="fh",kind="recap",season="2026",week="12",link="latest"} 2' in text
    assert 'ff_page_views_total{league="fh",kind="recap",season="2026",week="12",link="archive"} 1' in text
    assert 'ff_link_previews_total{league="fh",kind="recap",app="imessage"} 1' in text
    assert 'ff_link_previews_total{league="fh",kind="recap",app="teams"} 1' in text
    assert 'ff_site_views_total{page="home",league=""} 1' in text
    assert 'ff_site_views_total{page="league",league="fh"} 1' in text
    assert "ff_bot_requests_total 1" in text
    # Not reachable through Cloudflare.
    assert get_as(f"{base}/metrics", SAFARI, {"Cf-Connecting-Ip": "1.2.3.4"})[0] == 404
    assert get_as(f"{base}/metrics", SAFARI, {"X-Forwarded-For": "1.2.3.4"})[0] == 404


def test_public_privacy_and_lan_only_uploads(server):
    base, _ = server
    cf = {"Cf-Connecting-Ip": "203.0.113.9"}

    def via(url, method="GET", data=None, token=TOKEN, headers=None):
        r = urllib.request.Request(url, data=data, method=method, headers=headers or {})
        if token:
            r.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, resp.read(), dict(resp.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)

    assert req(f"{base}/api/pages/secretleague/recap/2026/3", "PUT", page("Hidden"))[0] == 201
    # Through Cloudflare: no league list on the home page or the API, but the
    # league's own links still work.
    status, body, headers = via(f"{base}/", headers=cf, token=None)
    assert status == 200 and b"secretleague" not in body and b"Use the link from your league" in body
    assert headers["Strict-Transport-Security"].startswith("max-age=")
    assert via(f"{base}/api/pages", headers=cf, token=None)[0] == 401
    assert via(f"{base}/api/pages", headers=cf)[0] == 200
    assert b"Hidden" in via(f"{base}/secretleague/recap/", headers=cf, token=None)[1]
    assert via(f"{base}/secretleague/", headers=cf, token=None)[0] == 200
    # Uploads and deletes through Cloudflare are refused even with the token.
    assert via(f"{base}/api/pages/secretleague/recap/2026/4", "PUT", page("x"), headers=cf)[0] == 403
    assert via(f"{base}/api/pages/secretleague/recap/2026/3", "DELETE", headers=cf)[0] == 403
    # On the LAN, everything is listed.
    assert b"secretleague" in req(f"{base}/", token=None)[1]
    assert req(f"{base}/api/pages", token=None)[0] == 200
