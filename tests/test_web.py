"""Tests for the fantasy pages web server (no network beyond localhost)."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest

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
    args = ["--url", base, "--league", "yahoo1", "--kind", "recap", "--season", "2026", "--week", "5"]
    assert publish_main([str(f), *args]) == 0
    assert f"{base}/yahoo1/recap/" in capsys.readouterr().out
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
