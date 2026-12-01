"""Traffic counters for Prometheus (GET /metrics), stdlib only.

What's counted, and what isn't:

* ff_page_views_total{league,kind,season,week,link} -- a person opening a
  report. `link` is "latest" (the stable /<league>/<kind>/ link people share)
  or "archive" (a specific week).
* ff_site_views_total{page,league} -- the site index and league pages.
* ff_link_previews_total{league,kind,app} -- a chat app fetching a page to
  unfurl a link (iMessage, Teams, Slack, ...): roughly "times shared".
* ff_bot_requests_total -- crawlers, monitors and scripts, not counted above.

No IP addresses, cookies or visitor IDs are kept: totals only. Counters live
in memory and start over when the pod restarts; Prometheus' increase()/rate()
handle that.
"""

from __future__ import annotations

import re
import threading
from collections import Counter

# Link unfurlers, by the app people see. iMessage sends
# "facebookexternalhit/1.1 Facebot Twitterbot/1.0".
PREVIEW_APPS = [
    ("teams", re.compile(r"SkypeUriPreview|TeamsBot|MicrosoftPreview|Teams/", re.I)),
    ("slack", re.compile(r"Slackbot|Slack-ImgProxy", re.I)),
    ("discord", re.compile(r"Discordbot", re.I)),
    ("whatsapp", re.compile(r"WhatsApp", re.I)),
    ("telegram", re.compile(r"TelegramBot", re.I)),
    ("signal", re.compile(r"Signal", re.I)),
    ("imessage", re.compile(r"facebookexternalhit|Facebot|Twitterbot", re.I)),
    ("other", re.compile(r"LinkedInBot|Embedly|Iframely|redditbot|Mastodon|preview", re.I)),
]
BOT_RE = re.compile(
    r"bot\b|bot/|crawl|spider|slurp|monitor|uptime|probe|blackbox|glance|headless|"
    r"curl|wget|python|go-http|java/|okhttp|axios|node-fetch|libwww|httpie|scrapy|ff-publish",
    re.I,
)


def classify(user_agent: str) -> tuple[str, str]:
    """("human" | "preview" | "bot", app) for a User-Agent."""
    ua = user_agent or ""
    if not ua.strip():
        return "bot", ""
    for app, rx in PREVIEW_APPS:
        if rx.search(ua):
            return "preview", app
    if BOT_RE.search(ua):
        return "bot", ""
    return "human", ""


def _label(v: object) -> str:
    return str(v).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.page_views: Counter[tuple] = Counter()
        self.site_views: Counter[tuple] = Counter()
        self.previews: Counter[tuple] = Counter()
        self.bots = 0

    def page(self, user_agent: str, league: str, kind: str, season: int, week: int, link: str) -> None:
        who, app = classify(user_agent)
        with self._lock:
            if who == "human":
                self.page_views[(league, kind, season, week, link)] += 1
            elif who == "preview":
                self.previews[(league, kind, app)] += 1
            else:
                self.bots += 1

    def site(self, user_agent: str, page: str, league: str = "") -> None:
        who, app = classify(user_agent)
        with self._lock:
            if who == "human":
                self.site_views[(page, league)] += 1
            elif who == "preview":
                self.previews[(league or "site", page, app)] += 1
            else:
                self.bots += 1

    def render(self) -> str:
        with self._lock:
            pv, sv, pr, bots = dict(self.page_views), dict(self.site_views), dict(self.previews), self.bots
        out = [
            "# HELP ff_page_views_total Report page views by people (bots and link unfurlers excluded).",
            "# TYPE ff_page_views_total counter",
        ]
        for (league, kind, season, week, link), n in sorted(pv.items()):
            out.append(f'ff_page_views_total{{league="{_label(league)}",kind="{_label(kind)}",'
                       f'season="{season}",week="{week}",link="{link}"}} {n}')
        out += ["# HELP ff_site_views_total Site index and league page views by people.",
                "# TYPE ff_site_views_total counter"]
        for (page, league), n in sorted(sv.items()):
            out.append(f'ff_site_views_total{{page="{_label(page)}",league="{_label(league)}"}} {n}')
        out += ["# HELP ff_link_previews_total Pages fetched by chat apps to unfurl a shared link.",
                "# TYPE ff_link_previews_total counter"]
        for (league, kind, app), n in sorted(pr.items()):
            out.append(f'ff_link_previews_total{{league="{_label(league)}",kind="{_label(kind)}",app="{app}"}} {n}')
        out += ["# HELP ff_bot_requests_total Page requests from crawlers, monitors and scripts.",
                "# TYPE ff_bot_requests_total counter",
                f"ff_bot_requests_total {bots}"]
        return "\n".join(out) + "\n"
