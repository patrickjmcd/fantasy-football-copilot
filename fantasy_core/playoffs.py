"""Playoff odds: season-to-date team strength plus a Monte Carlo of the
remaining regular season.

Platform-neutral: ESPN builds the input from its API (`mcp_espn.client`),
Yahoo from scraped standings/scoreboard pages, both as the same dict:

    {
      "playoff_teams": 6,            # how many make it
      "byes": 2,                     # top seeds that skip round 1 (0 if none)
      "points_spots": 0,             # of those spots, how many go to the highest
                                     # points for among teams that missed on record
      "reg_season_weeks": 14,
      "teams": [
        {"name": "Team A", "scores": [112.3, 98.1, ...],   # weeks played, in order
         "wins": 7, "losses": 4, "ties": 0, "points_for": 1301.2},
        ...
      ],
      "remaining": [{"week": 12, "home": "Team A", "away": "Team B"}, ...]
    }

`wins`/`losses`/`ties`/`points_for` are optional when `scores` and
`opponents` are given (derived from them). Without weekly `scores`, give
`wins`, `losses`, `points_for` (and ideally `points_against`): the team's
average is PF / games, its spread is the league-typical 18% of that, and
all-play and last-3 form are left out (shown as unknown).

Seeding is by record, then points for (the default tiebreaker on both ESPN
and Yahoo). With `"tiebreaker": "head_to_head"` (Yahoo's "best regular
season record vs opponent"), teams tied on record are ordered by their
head-to-head win percentage against the other tied teams, then points for;
that needs each team's `opponents` (same order as `scores`). With `points_spots: N`, the first `playoff_teams - N` spots go by
record and the last N to the highest points for among everyone else (for
example: top 5 by record, then the best-scoring remaining team is the 6
seed). Byes always go to the top record seeds.

A remaining game may carry `"winner": "<team>"` to ask "what if": it counts
as a win for that team in every simulated season (see `swing`).
"""

from __future__ import annotations

import math
import random
import statistics
from dataclasses import dataclass, field

# How many league-average games each team's numbers are blended with: early in
# the season one 160-point week shouldn't make a team a juggernaut.
_SHRINK_GAMES = 3
# Weight on the last three weeks vs. the full season, for recent form.
_RECENT_WEIGHT = 0.25


@dataclass
class TeamOdds:
    name: str
    wins: float
    losses: float
    ties: float
    points_for: float
    games: int
    mean: float  # season average score
    sd: float
    recent_mean: float  # last three weeks
    all_play_wins: int
    all_play_losses: int
    pyth_wins: float
    projected_mean: float  # what the simulation draws around
    remaining_opp_mean: float | None  # avg projected score of remaining opponents
    playoff_pct: float = 0.0
    bye_pct: float = 0.0
    avg_seed: float = 0.0
    avg_final_wins: float = 0.0
    seed_pct: list[float] = field(default_factory=list)  # index 0 = 1st seed
    status: str = ""  # "clinched", "eliminated" or ""
    has_weekly: bool = True  # False: built from standings totals only
    points_spot_pct: float = 0.0  # share of seasons it got in via the points-for spot

    @property
    def record(self) -> str:
        r = f"{self.wins:g}-{self.losses:g}"
        return r + (f"-{self.ties:g}" if self.ties else "")

    @property
    def all_play(self) -> str:
        if not self.has_weekly:
            return "-"
        return f"{self.all_play_wins}-{self.all_play_losses}"

    @property
    def all_play_pct(self) -> float:
        n = self.all_play_wins + self.all_play_losses
        return self.all_play_wins / n if n else 0.0

    @property
    def luck(self) -> float:
        return self.wins + self.ties / 2 - self.pyth_wins


def _record_from(team: dict, others: dict[str, list[float]]) -> tuple[float, float, float]:
    w = l = t = 0
    for week, opp in enumerate(team["opponents"]):
        mine, theirs = team["scores"][week], others[opp][week]
        if mine > theirs:
            w += 1
        elif mine < theirs:
            l += 1
        else:
            t += 1
    return w, l, t


def _h2h_pct(name: str, group: list[str], h2h: dict[tuple[str, str], float]) -> float:
    w = sum(h2h.get((name, o), 0.0) for o in group if o != name)
    l = sum(h2h.get((o, name), 0.0) for o in group if o != name)
    return w / (w + l) if w + l else 0.5


def seed_order(wins: dict[str, float], pf: dict[str, float], spots: int, points_spots: int = 0,
               h2h: dict[tuple[str, str], float] | None = None) -> list[str]:
    """Every team in seed order: record (then the tiebreaker) for the first
    `spots - points_spots` places, then the best points-for teams left over,
    then everyone else by record. The tiebreaker is points for, or with `h2h`
    (wins of a over b, keyed (a, b)) head-to-head among the tied teams first."""
    order = sorted(wins, key=lambda n: (wins[n], pf[n]), reverse=True)
    if h2h is not None:
        groups: dict[float, list[str]] = {}
        for n in order:
            groups.setdefault(wins[n], []).append(n)
        order = [n for w in sorted(groups, reverse=True)
                 for n in sorted(groups[w], key=lambda n: (_h2h_pct(n, groups[w], h2h), pf[n]), reverse=True)]
    if not points_spots:
        return order
    by_record = order[: spots - points_spots]
    rest = order[spots - points_spots:]
    by_points = sorted(rest, key=lambda n: pf[n], reverse=True)[:points_spots]
    return by_record + by_points + [n for n in rest if n not in by_points]


def _clinch_status(name: str, wins: dict[str, float], left: dict[str, int], spots: int,
                   points_spots: int = 0, games_left: bool = True) -> str:
    """Conservative clinch/elimination from win bounds alone (ignores that
    teams play each other, so it never claims more than is certain). A
    points-for spot can't be ruled out while games remain, so with one a team
    is only eliminated once the season is over."""
    record_spots = spots - points_spots
    my_min, my_max = wins[name], wins[name] + left[name]
    others = [n for n in wins if n != name]
    can_reach_me = sum(1 for n in others if wins[n] + left[n] >= my_min)
    if can_reach_me < record_spots:
        return "clinched"
    locked_above = sum(1 for n in others if wins[n] > my_max)
    if points_spots and games_left:
        return ""  # points for is unbounded until the last game ends
    if locked_above >= record_spots and not points_spots:
        return "eliminated"
    return ""


def playoff_odds(data: dict, sims: int = 20000, seed: int | None = None) -> list[TeamOdds]:
    """Season summary and playoff odds for every team, best odds first."""
    spots = int(data["playoff_teams"])
    byes = int(data.get("byes", 0))
    points_spots = int(data.get("points_spots", 0))
    if not 0 <= points_spots <= spots or byes > spots - points_spots:
        raise ValueError("points_spots/byes don't fit in playoff_teams")
    teams_in = data["teams"]
    have_scores = all(t.get("scores") for t in teams_in)
    if not have_scores:
        for t in teams_in:
            g = int(t["wins"] + t["losses"] + t.get("ties", 0))
            if not g:
                raise ValueError("need at least one completed week")
        scores = {t["name"]: [float(t["points_for"]) / int(t["wins"] + t["losses"] + t.get("ties", 0))]
                  * int(t["wins"] + t["losses"] + t.get("ties", 0)) for t in teams_in}
    else:
        scores = {t["name"]: [float(s) for s in t["scores"]] for t in teams_in}
    names = list(scores)
    games = {n: len(s) for n, s in scores.items()}

    tiebreaker = data.get("tiebreaker", "points_for")
    if tiebreaker not in ("points_for", "head_to_head"):
        raise ValueError(f"unknown tiebreaker {tiebreaker!r}")
    base_h2h: dict[tuple[str, str], float] | None = None
    if tiebreaker == "head_to_head":
        if not have_scores or not all(t.get("opponents") for t in teams_in):
            raise ValueError("head_to_head tiebreaker needs every team's scores and opponents")
        base_h2h = {}
        for t in teams_in:
            n = t["name"]
            for week, opp in enumerate(t["opponents"]):
                # Each game is seen from both sides: credit only the winner's
                # side (half each for a tie) so it counts once.
                mine, theirs = scores[n][week], scores[opp][week]
                if mine >= theirs:
                    credit = 1.0 if mine > theirs else 0.5
                    base_h2h[(n, opp)] = base_h2h.get((n, opp), 0.0) + credit

    all_scores = [s for ss in scores.values() for s in ss]
    if len(all_scores) < 2:
        raise ValueError("need at least one completed week")
    lg_mean = statistics.fmean(all_scores)
    lg_sd = statistics.pstdev(all_scores) if have_scores else 0.18 * lg_mean

    # All-play: every week, a team "beats" everyone who scored less.
    weeks = min(games.values()) if have_scores else 0
    ap = {n: [0, 0] for n in names}
    for w in range(weeks):
        week_scores = {n: scores[n][w] for n in names}
        for n in names:
            ap[n][0] += sum(1 for m in names if m != n and week_scores[m] < week_scores[n])
            ap[n][1] += sum(1 for m in names if m != n and week_scores[m] > week_scores[n])

    teams: dict[str, TeamOdds] = {}
    for t in teams_in:
        n = t["name"]
        ss = scores[n]
        g = len(ss)
        if "wins" in t:
            w, l, ti = float(t["wins"]), float(t["losses"]), float(t.get("ties", 0))
        else:
            w, l, ti = _record_from(t, scores)
        pf = float(t.get("points_for", sum(ss)))
        pa = float(t["points_against"]) if "points_against" in t else None
        mean = statistics.fmean(ss)
        sd = statistics.pstdev(ss) if g > 1 and have_scores else lg_sd
        recent = statistics.fmean(ss[-3:])
        form = (1 - _RECENT_WEIGHT) * mean + _RECENT_WEIGHT * recent
        proj = (g * form + _SHRINK_GAMES * lg_mean) / (g + _SHRINK_GAMES)
        proj_sd = math.sqrt((g * sd**2 + _SHRINK_GAMES * lg_sd**2) / (g + _SHRINK_GAMES))
        if pa is None and not have_scores:
            raise ValueError(f"{n}: give weekly scores or points_against")
        if pa is None:
            # Without points against, use expected wins from all-play instead.
            apw, apl = ap[n]
            pyth = (apw / (apw + apl)) * g if apw + apl else 0.0
        else:
            pyth = (pf**2 / (pf**2 + pa**2)) * g if pf or pa else 0.0
        teams[n] = TeamOdds(
            name=n, wins=w, losses=l, ties=ti, points_for=pf, games=g,
            mean=mean, sd=proj_sd, recent_mean=recent,
            all_play_wins=ap[n][0], all_play_losses=ap[n][1], pyth_wins=pyth,
            projected_mean=proj, remaining_opp_mean=None,
            seed_pct=[0.0] * len(names), has_weekly=have_scores,
        )

    remaining = [(m["home"], m["away"], m.get("winner")) for m in data.get("remaining", [])]
    for a, b, w in remaining:
        for x in (a, b):
            if x not in teams:
                raise ValueError(f"remaining schedule names unknown team {x!r}")
        if w is not None and w not in (a, b):
            raise ValueError(f"winner {w!r} isn't in {a} vs {b}")
    left = {n: 0 for n in names}
    opp_sum = {n: 0.0 for n in names}
    for a, b, _ in remaining:
        opp_sum[a] += teams[b].projected_mean
        opp_sum[b] += teams[a].projected_mean
        left[a] += 1
        left[b] += 1
    for n in names:
        teams[n].remaining_opp_mean = opp_sum[n] / left[n] if left[n] else None

    base_wins = {n: teams[n].wins + teams[n].ties / 2 for n in names}
    for a, b, w in remaining:  # decided games count now for clinching
        if w is not None:
            base_wins[w] += 1
            left[a] -= 1
            left[b] -= 1
    for n in names:
        teams[n].status = _clinch_status(n, base_wins, left, spots, points_spots, any(left.values()))

    rng = random.Random(seed)
    made = {n: 0 for n in names}
    bye = {n: 0 for n in names}
    via_pts = {n: 0 for n in names}
    seed_sum = {n: 0 for n in names}
    win_sum = {n: 0.0 for n in names}
    seed_count = {n: [0] * len(names) for n in names}
    for _ in range(sims):
        wins = dict(base_wins)
        pf = {n: teams[n].points_for for n in names}
        h2h = dict(base_h2h) if base_h2h is not None else None
        for a, b, w in remaining:
            sa = rng.gauss(teams[a].projected_mean, teams[a].sd)
            sb = rng.gauss(teams[b].projected_mean, teams[b].sd)
            if w is not None:  # already in base_wins; keep the scores consistent
                if (w == a) != (sa > sb):
                    sa, sb = sb, sa
            else:
                wins[a if sa > sb else b] += 1
            pf[a] += sa
            pf[b] += sb
            if h2h is not None:
                pair = (a, b) if sa > sb else (b, a)
                h2h[pair] = h2h.get(pair, 0.0) + 1
        order = seed_order(wins, pf, spots, points_spots, h2h)
        for i, n in enumerate(order):
            seed_count[n][i] += 1
            seed_sum[n] += i + 1
            win_sum[n] += wins[n]
            if i < spots:
                made[n] += 1
                if i >= spots - points_spots:
                    via_pts[n] += 1
            if i < byes:
                bye[n] += 1

    for n in names:
        t = teams[n]
        t.playoff_pct = made[n] / sims
        t.bye_pct = bye[n] / sims
        t.points_spot_pct = via_pts[n] / sims
        t.avg_seed = seed_sum[n] / sims
        t.avg_final_wins = win_sum[n] / sims
        t.seed_pct = [c / sims for c in seed_count[n]]
        # Sampling can't prove certainty; the bounds check can.
        if t.status == "clinched":
            t.playoff_pct = 1.0
        elif t.status == "eliminated":
            t.playoff_pct = 0.0
            t.bye_pct = 0.0

    return sorted(teams.values(), key=lambda t: (-t.playoff_pct, t.avg_seed))


def swing(data: dict, week: int, home: str, away: str, sims: int = 20000,
          seed: int | None = None) -> dict[str, dict[str, float]]:
    """Playoff odds for every team if `home` wins that game, and if `away`
    does: {"<home>": {team: pct, ...}, "<away>": {...}}."""
    out = {}
    for winner in (home, away):
        d = dict(data)
        d["remaining"] = [
            dict(m, winner=winner) if (m["week"], m["home"], m["away"]) == (week, home, away) else m
            for m in data["remaining"]
        ]
        if d["remaining"] == data["remaining"]:
            raise ValueError(f"no week {week} game {home} vs {away}")
        out[winner] = {t.name: t.playoff_pct for t in playoff_odds(d, sims=sims, seed=seed)}
    return out


def odds_tier(t: TeamOdds) -> str:
    """A label for the page's chips."""
    if t.status == "clinched":
        return "CLINCHED"
    if t.status == "eliminated":
        return "ELIMINATED"
    p = t.playoff_pct
    if p >= 0.9:
        return "LOCK"
    if p >= 0.65:
        return "LIKELY"
    if p >= 0.35:
        return "BUBBLE"
    if p >= 0.1:
        return "LONG SHOT"
    return "ON LIFE SUPPORT"


def format_playoff_table(odds: list[TeamOdds], spots: int, byes: int = 0, points_spots: int = 0) -> str:
    """Plain-text table for the CLI/MCP tool; the skill turns it into the page."""
    lines = [
        f"{'Team':<28} {'Rec':>7} {'PF':>8} {'Avg':>6} {'L3':>6} {'AllPlay':>8} "
        f"{'Luck':>5} {'SOS':>6} {'ProjW':>6} {'Seed':>5} {'Playoff':>8}"
        + (f" {'Bye':>6}" if byes else "") + "  Tier",
    ]
    for t in odds:
        sos = f"{t.remaining_opp_mean:6.1f}" if t.remaining_opp_mean is not None else "     -"
        lines.append(
            f"{t.name[:28]:<28} {t.record:>7} {t.points_for:8.1f} {t.mean:6.1f} "
            + (f"{t.recent_mean:6.1f} " if t.has_weekly else "     - ")
            + f"{t.all_play:>8} {t.luck:+5.1f} {sos} {t.avg_final_wins:6.1f} {t.avg_seed:5.1f} "
            + f"{t.playoff_pct:8.1%}" + (f" {t.bye_pct:6.1%}" if byes else "") + f"  {odds_tier(t)}"
        )
    lines.append(
        f"\n{spots} playoff spots" + (
            f" ({spots - points_spots} by record, {points_spots} to the highest points for of the rest)"
            if points_spots else "") + (f", top {byes} get byes" if byes else "")
        + ". SOS = average projected score of remaining opponents. Luck = actual wins"
        " minus expected (Pythagorean when points against is known, else all-play)."
    )
    return "\n".join(lines)
