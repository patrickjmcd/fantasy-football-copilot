"""Upload a weekly page to the fantasy pages server.

    ff-publish page.html --league espn --kind preview --season 2026 --week 13
    ff-publish --delete --league espn --kind preview --season 2026 --week 13

Reads FF_WEB_URL (default https://ff.pmcd.dev) and FF_WEB_TOKEN from the
environment or this repo's .env.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_URL = "https://ff.pmcd.dev"


def _load_dotenv() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    load_dotenv()  # and the current directory's, if any


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", nargs="?", help="HTML file to upload")
    ap.add_argument("--league", required=True, help="league slug, e.g. espn, yahoo1, yahoo2")
    ap.add_argument("--kind", required=True, help="preview or recap")
    ap.add_argument("--season", required=True, type=int)
    ap.add_argument("--week", required=True, type=int)
    ap.add_argument("--delete", action="store_true", help="delete that week's page instead")
    ap.add_argument("--url", help=f"server base URL (default $FF_WEB_URL or {DEFAULT_URL})")
    args = ap.parse_args(argv)

    _load_dotenv()
    base = (args.url or os.environ.get("FF_WEB_URL") or DEFAULT_URL).rstrip("/")
    token = os.environ.get("FF_WEB_TOKEN")
    if not token:
        print("FF_WEB_TOKEN is not set (environment or .env)", file=sys.stderr)
        return 2

    endpoint = f"{base}/api/pages/{args.league}/{args.kind}/{args.season}/{args.week}"
    if args.delete:
        req = urllib.request.Request(endpoint, method="DELETE")
    else:
        if not args.file:
            ap.error("a file is required unless --delete is given")
        data = Path(args.file).read_bytes()
        req = urllib.request.Request(endpoint, data=data, method="PUT")
        req.add_header("Content-Type", "text/html; charset=utf-8")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("User-Agent", "ff-publish")

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        print(f"{e.code} {e.reason}: {e.read().decode(errors='replace').strip()}", file=sys.stderr)
        return 1
    except urllib.error.URLError as e:
        print(f"could not reach {base}: {e.reason}", file=sys.stderr)
        return 1

    if args.delete:
        print(f"deleted {base}{result.get('deleted', '')}")
    else:
        print(f"week:   {base}{result['path']}")
        print(f"latest: {base}{result['latest_path']}"
              + ("" if result.get("is_latest") else "  (a newer week is still the latest)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
