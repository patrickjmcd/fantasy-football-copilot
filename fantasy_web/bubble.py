"""The Bubble Watch page, on the broadcast theme (see `fantasy_web.theme`).

cfg keys: slug, league_name, accent, data (input dict), kicker, after (e.g.
"After Week 12 of 16"), meta (list of hero chips), lower_tab, lower_h2,
lower_p, ticker (list of (label, html)), cases {team: html}, games
[(week, home, away, html)], rules_caption, notes, footer, display_extra
{team: (wins, losses)} extra decided results to add to the shown record,
live {team} teams whose current game is still being played, pf_label.
"""

from __future__ import annotations

import html

from fantasy_core.playoffs import odds_tier, playoff_odds, seed_order
from fantasy_web.theme import page_foot, page_head, top_bar
TIER_CHIP = {"CLINCHED": "good solid", "LOCK": "good", "LIKELY": "info", "BUBBLE": "gold",
             "LONG SHOT": "warn", "ON LIFE SUPPORT": "bad", "ELIMINATED": "mute"}


def e(s):
    return html.escape(s, quote=False)


def nm(s):
    """A team name for display: escaped, with break points after slashes so
    names like "spBv1.0/jags/superbowl/champ27" wrap at the slashes."""
    return e(s).replace("/", "/<wbr>")


def pct(p, clinched=False):
    if p >= 0.9995 and (p < 1 or not clinched):
        return "&gt;99.9%"
    if 0 < p < 0.0005:
        return "&lt;0.1%"
    if p == 0:
        return "0%"
    return f"{p:.1%}"


def short_pct(p, clinched=False):
    if clinched:
        return "100%"
    if p >= 0.995:
        return "&gt;99%"
    if 0 < p < 0.005:
        return "&lt;1%"
    return f"{p:.0%}"


def chip(text, cls):
    return f'<span class="bc-chip {cls}">{text}</span>'


def render(cfg: dict) -> str:
    data = cfg["data"]
    odds = playoff_odds(data, sims=20000, seed=1)
    by = {t.name: t for t in odds}
    spots, pts, byes = data["playoff_teams"], data.get("points_spots", 0), data.get("byes", 0)
    extra = cfg.get("display_extra", {})
    live = cfg.get("live", set())

    # Shown records include decided-but-unplayed results; seeds follow them.
    wins = {n: t.wins + t.ties / 2 + extra.get(n, (0, 0))[0] for n, t in by.items()}
    losses = {n: t.losses + extra.get(n, (0, 0))[1] for n, t in by.items()}
    h2h = None
    if data.get("tiebreaker") == "head_to_head":
        h2h = {}
        sc = {t["name"]: t for t in data["teams"]}
        for t in data["teams"]:
            for i, o in enumerate(t["opponents"]):
                if t["scores"][i] > sc[o]["scores"][i]:
                    h2h[(t["name"], o)] = h2h.get((t["name"], o), 0) + 1
        for m in data["remaining"]:
            if m.get("winner"):
                loser = m["away"] if m["winner"] == m["home"] else m["home"]
                h2h[(m["winner"], loser)] = h2h.get((m["winner"], loser), 0) + 1
    order_now = seed_order(wins, {n: t.points_for for n, t in by.items()}, spots, pts, h2h)
    seed_now = {n: i + 1 for i, n in enumerate(order_now)}

    def rec(n):
        t = by[n]
        r = f"{wins[n] - t.ties / 2:g}-{losses[n]:g}" + (f"-{t.ties:g}" if t.ties else "")
        return r

    opp = {n: [] for n in by}
    for m in data["remaining"]:
        if m.get("winner"):
            continue
        opp[m["home"]].append((m["week"], m["away"]))
        opp[m["away"]].append((m["week"], m["home"]))

    def tier_chip(t):
        tier = odds_tier(t)
        return chip(tier, TIER_CHIP[tier])

    def pts_tag(n):
        if pts and spots - pts < seed_now[n] <= spots:
            return " " + chip("PF", "gold")
        return ""

    def live_tag(n):
        return " " + chip("Wk 12 live", "mute") if n in live else ""

    # --- board -----------------------------------------------------------------
    rows = []
    for n in order_now:
        t = by[n]
        cl = t.status == "clinched"
        fill = 100 * t.playoff_pct
        bar_cls = "bar" if t.playoff_pct > 0 else "bar muted"
        rows.append(
            f'<tr{" class=cut" if seed_now[n] == spots else ""}>'
            f'<td class="rank">{seed_now[n]}</td>'
            f'<td class="team">{nm(n)}{pts_tag(n)}{live_tag(n)}</td>'
            f'<td class="num big">{rec(n)}</td>'
            f'<td><div class="{bar_cls}" role="img" aria-label="Playoff odds {pct(t.playoff_pct, cl)}">'
            f'<div class="track"><div class="fill" style="width:{fill:.1f}%"></div></div>'
            f'<span class="val">{short_pct(t.playoff_pct, cl)}</span></div></td>'
            + (f'<td class="num">{short_pct(t.bye_pct) if t.bye_pct else "&ndash;"}</td>' if byes else "")
            + f'<td class="xwide">{tier_chip(t)}</td>'
            f'<td class="num wide">{t.all_play}</td>'
            f'<td class="num wide">{t.luck:+.1f}</td>'
            f'<td class="num wide">{f"{t.remaining_opp_mean:.1f}" if t.remaining_opp_mean else "&ndash;"}</td>'
            f'<td class="num wide">{t.points_for:.1f}</td>'
            + (f'<td class="num wide">{short_pct(t.points_spot_pct) if t.points_spot_pct else "&ndash;"}</td>' if pts else "")
            + "</tr>"
        )
        if seed_now[n] == spots:
            ncols = 9 + (1 if byes else 0) + (1 if pts else 0)
            rows.append(f'<tr class="cut-label"><td colspan="{ncols}"><span>Playoff line</span></td></tr>')
    head = ('<tr><th>#</th><th>Team</th><th class="num">Rec</th><th>Playoffs</th>'
            + ('<th class="num">Bye</th>' if byes else "")
            + '<th class="xwide">Tier</th><th class="num wide">All-Play</th><th class="num wide">Luck</th>'
            '<th class="num wide">SOS</th>'
            f'<th class="num wide">{cfg.get("pf_label", "PF")}</th>'
            + ('<th class="num wide">Via PF</th>' if pts else "") + "</tr>")

    # --- cards -------------------------------------------------------------------
    cards = []
    for t in odds:
        n = t.name
        cl = t.status == "clinched"
        sched = ", ".join(f"<b>W{w}</b> {e(o)}" for w, o in sorted(opp[n])) or "Regular season over"
        stats = [("All-play", t.all_play), ("Avg", f"{t.mean:.1f}"), ("Last 3", f"{t.recent_mean:.1f}"),
                 ("SOS", f"{t.remaining_opp_mean:.1f}" if t.remaining_opp_mean else "&ndash;"),
                 ("Proj W", f"{t.avg_final_wins:.1f}")]
        stats.append(("Via PF", short_pct(t.points_spot_pct)) if pts else
                     ("Bye", short_pct(t.bye_pct)) if byes else ("Avg seed", f"{t.avg_seed:.1f}"))
        luck = chip(f"Luck {t.luck:+.1f}", "mute")
        cards.append(f"""
<article class="bc-card">
  <div class="head"><div class="seed">{seed_now[n]}</div>
    <div class="name"><h3>{nm(n)}</h3><div class="sub">{rec(n)} &middot; seed {seed_now[n]} today{" &middot; Wk 12 live" if n in live else ""}</div></div>
    <div class="pct"><span class="n">{short_pct(t.playoff_pct, cl)}</span><span class="l">Playoffs</span></div></div>
  <div class="stats">{"".join(f'<div><span class="l">{l}</span><span class="v">{v}</span></div>' for l, v in stats)}</div>
  <div class="chips">{tier_chip(t)}{luck}</div>
  <div class="body">{cfg["cases"][n]}</div>
  <div class="left">Left: {sched}</div>
</article>""")

    # --- what to watch -----------------------------------------------------------
    games = []
    for wk, a, b, note in cfg["games"]:
        games.append(f"""
<article class="bc-matchup">
  <div class="wk"><span>Week {wk}</span><span>{rec(a)} vs {rec(b)}</span></div>
  <div class="side"><span class="t">{nm(a)}</span><span class="score">{short_pct(by[a].playoff_pct, by[a].status == "clinched")}</span></div>
  <div class="side"><span class="t">{nm(b)}</span><span class="score">{short_pct(by[b].playoff_pct, by[b].status == "clinched")}</span></div>
  <p>{note}</p>
</article>""")

    ticker = "".join(f'<div><span class="lbl">{l}</span>{h}</div>' for l, h in cfg["ticker"])
    meta = "".join(f"<span>{m}</span>" for m in cfg["meta"])
    title = f"The Bubble Watch: {cfg['league_name']}"
    return page_head(title, cfg["league_name"], cfg["accent"]) + top_bar(cfg["slug"], cfg["league_name"], "Playoff race") + f"""

<header class="bc-hero">
  <p class="bc-kicker">{e(cfg['league_name'])} &middot; {cfg['after']}</p>
  <h1 class="bc-title">The <span class="hl">Bubble</span> Watch</h1>
  <p class="bc-sub">{cfg['kicker']}</p>
  <div class="bc-meta">{meta}</div>
</header>

<section class="bc-lower">
  <div class="tab">{cfg['lower_tab']}</div>
  <div class="body"><h2>{cfg['lower_h2']}</h2><p>{cfg['lower_p']}</p></div>
</section>

<div class="bc-ticker">{ticker}</div>

<div class="bc-section"><h2>The Board</h2><span class="note">All {len(odds)} teams, seeded as of today</span></div>
<div class="bc-table-wrap">
<table class="bc-table bc-board">
<caption>{cfg['rules_caption']}</caption>
<thead>{head}</thead>
<tbody>
{"".join(rows)}
</tbody>
</table>
</div>
<p class="bc-foot" style="margin-top:6px;border:0;padding-top:0">{cfg['notes']}</p>

<div class="bc-section"><h2>What to Watch</h2><span class="note">Playoff odds after each result, from the same simulation</span></div>
<div class="bc-matchups">{"".join(games)}</div>

<div class="bc-section"><h2>The Cases</h2><span class="note">Best odds first</span></div>
<div class="bc-cards">{"".join(cards)}</div>

""" + page_foot(cfg["footer"])
