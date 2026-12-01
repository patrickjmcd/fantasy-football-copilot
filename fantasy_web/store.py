"""On-disk page store for the fantasy pages web server.

Layout under the data directory:

    <league>/<kind>/<season>-w<week>.html      e.g. espn/preview/2026-w13.html
    <league>/<kind>/<season>-w<week>.png       its share card (optional)

`league` is a short slug such as `espn` or `yahoo1`, and `kind` is `preview`
(The Morning Line), `recap` (Roster Malpractice) or `playoffs` (The Bubble
Watch). The newest season/week
for a league+kind is its "latest" page.
"""

from __future__ import annotations

import html
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
FILE_RE = re.compile(r"^(\d{4})-w(\d{2})\.html$")
TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
# Optional page metadata the site index uses:
#   <meta name="ff:league" content="FH Fall 08'">   league display name
#   <meta name="ff:accent" content="#e4572e">      league color
META_RE = re.compile(r'<meta\s+name="ff:(league|accent)"\s+content="([^"]*)"', re.IGNORECASE)
# Older pages carry their color only as a CSS variable.
ACCENT_CSS_RE = re.compile(r"--accent\s*:\s*(#[0-9a-fA-F]{6})\b")
HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

KIND_LABELS = {
    "preview": "The Morning Line",
    "recap": "Roster Malpractice",
    "playoffs": "The Bubble Watch",
}

MIN_SEASON, MAX_SEASON = 2000, 2100
MIN_WEEK, MAX_WEEK = 0, 25  # 0 for preseason/draft pieces
MAX_PAGE_BYTES = 5 * 1024 * 1024


class InvalidKey(ValueError):
    """A league, kind, season or week that isn't allowed."""


@dataclass(frozen=True)
class PageKey:
    league: str
    kind: str
    season: int
    week: int

    @classmethod
    def parse(cls, league: str, kind: str, season: str | int, week: str | int) -> "PageKey":
        if not SLUG_RE.match(league):
            raise InvalidKey(f"bad league slug {league!r} (lowercase letters, digits, dashes)")
        if not SLUG_RE.match(kind):
            raise InvalidKey(f"bad kind slug {kind!r} (lowercase letters, digits, dashes)")
        try:
            season_i, week_i = int(season), int(week)
        except (TypeError, ValueError):
            raise InvalidKey("season and week must be integers") from None
        if not MIN_SEASON <= season_i <= MAX_SEASON:
            raise InvalidKey(f"season must be {MIN_SEASON}-{MAX_SEASON}")
        if not MIN_WEEK <= week_i <= MAX_WEEK:
            raise InvalidKey(f"week must be {MIN_WEEK}-{MAX_WEEK}")
        return cls(league, kind, season_i, week_i)

    @property
    def filename(self) -> str:
        return f"{self.season}-w{self.week:02d}.html"

    @property
    def archive_path(self) -> str:
        return f"/{self.league}/{self.kind}/{self.season}/{self.week}/"

    @property
    def latest_path(self) -> str:
        return f"/{self.league}/{self.kind}/"


@dataclass(frozen=True)
class Page:
    key: PageKey
    title: str
    updated: datetime
    size: int
    league_name: str | None = None
    accent: str | None = None


class PageStore:
    def __init__(self, root: str | os.PathLike[str]):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: PageKey) -> Path:
        # Every component is regex-validated, so this can't escape root.
        return self.root / key.league / key.kind / key.filename

    def put(self, key: PageKey, body: bytes) -> bool:
        """Write a page atomically. Returns True if it was newly created."""
        if len(body) > MAX_PAGE_BYTES:
            raise ValueError(f"page exceeds {MAX_PAGE_BYTES} bytes")
        body.decode("utf-8")  # reject non-UTF-8 early (raises UnicodeDecodeError)
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        created = not path.exists()
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".upload-", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(body)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o644)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return created

    def _card_path(self, key: PageKey) -> Path:
        return self._path(key).with_suffix(".png")

    def put_card(self, key: PageKey, png: bytes) -> None:
        """Store a page's share card (PNG) next to it, atomically."""
        path = self._card_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".upload-", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(png)
            os.chmod(tmp, 0o644)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def get_card(self, key: PageKey) -> bytes | None:
        try:
            return self._card_path(key).read_bytes()
        except FileNotFoundError:
            return None

    def card_version(self, key: PageKey) -> int | None:
        """The card's mtime, for cache-busting its URL; None if there is no card."""
        try:
            return int(self._card_path(key).stat().st_mtime)
        except FileNotFoundError:
            return None

    def get(self, key: PageKey) -> bytes | None:
        try:
            return self._path(key).read_bytes()
        except FileNotFoundError:
            return None

    def delete(self, key: PageKey) -> bool:
        self._card_path(key).unlink(missing_ok=True)
        try:
            self._path(key).unlink()
        except FileNotFoundError:
            return False
        return True

    def list(self, league: str | None = None, kind: str | None = None) -> list[Page]:
        """All pages, newest season/week first within each league+kind."""
        pages: list[Page] = []
        for league_dir in sorted(self.root.iterdir()) if self.root.exists() else []:
            if not league_dir.is_dir() or not SLUG_RE.match(league_dir.name):
                continue
            if league and league_dir.name != league:
                continue
            for kind_dir in sorted(league_dir.iterdir()):
                if not kind_dir.is_dir() or not SLUG_RE.match(kind_dir.name):
                    continue
                if kind and kind_dir.name != kind:
                    continue
                for f in kind_dir.iterdir():
                    m = FILE_RE.match(f.name)
                    if not m:
                        continue
                    try:
                        key = PageKey.parse(league_dir.name, kind_dir.name, m[1], m[2])
                        st = f.stat()
                    except (InvalidKey, FileNotFoundError):
                        continue
                    title, league_name, accent = _read_meta(f)
                    pages.append(
                        Page(
                            key=key,
                            title=title or _default_title(key),
                            updated=datetime.fromtimestamp(st.st_mtime, tz=timezone.utc),
                            size=st.st_size,
                            league_name=league_name,
                            accent=accent,
                        )
                    )
        pages.sort(key=lambda p: (p.key.league, p.key.kind, -p.key.season, -p.key.week))
        return pages

    def latest(self, league: str, kind: str) -> Page | None:
        pages = self.list(league, kind)
        return pages[0] if pages else None


def _default_title(key: PageKey) -> str:
    label = KIND_LABELS.get(key.kind, key.kind.title())
    return f"{label} — {key.league} — {key.season} week {key.week}"


def _read_meta(path: Path) -> tuple[str | None, str | None, str | None]:
    """(title, league display name, accent color) from a page's <head>."""
    try:
        with path.open("rb") as f:
            head = f.read(64 * 1024).decode("utf-8", errors="replace")
    except OSError:
        return None, None, None
    m = TITLE_RE.search(head)
    title = " ".join(html.unescape(m[1]).split()) if m else None
    meta = {k.lower(): html.unescape(v).strip() for k, v in META_RE.findall(head)}
    league_name = meta.get("league") or None
    accent = meta.get("accent")
    if not (accent and HEX_RE.match(accent)):
        css = ACCENT_CSS_RE.search(head)
        accent = css[1] if css else None
    return title or None, league_name, accent.lower() if accent else None
