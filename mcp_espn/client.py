"""ESPN Fantasy Football client.

ESPN has no official public API. This wraps the community ``espn-api`` library,
which hits the same private ``fantasy.espn.com/apis/v3`` endpoints the website
uses. Private leagues require two browser cookies, ``espn_s2`` and ``SWID``,
which you copy from a logged-in ESPN session.
"""

from __future__ import annotations

import json
import os
import time

from dotenv import load_dotenv
from espn_api.football import League

from fantasy_core import (
    DraftFormat,
    DraftPick,
    DraftState,
    Player,
    Position,
    RosterMove,
    RosterSettings,
    TeamTransactions,
    Transaction,
    WeeklyPlayerResult,
    WeeklyRecap,
    replacement_levels,
)

load_dotenv()

# ESPN's numeric roster-slot ids -> our positions. Slot ids are stable across
# seasons; the multi-position slots (FLEX etc.) are handled separately.
_SLOT_TO_POSITION = {
    0: Position.QB,
    2: Position.RB,
    4: Position.WR,
    6: Position.TE,
    16: Position.DST,
    17: Position.K,
}
_FLEX_SLOT = 23  # RB/WR/TE
_SUPERFLEX_SLOT = 7  # OP (QB/RB/WR/TE) in some leagues


def _config() -> dict:
    return {
        "league_id": os.environ.get("ESPN_LEAGUE_ID"),
        "year": int(os.environ.get("ESPN_SEASON", "2026")),
        "espn_s2": os.environ.get("ESPN_S2"),
        "swid": os.environ.get("ESPN_SWID"),
        "team_id": os.environ.get("ESPN_TEAM_ID"),
    }


def _connect() -> League:
    cfg = _config()
    if not cfg["league_id"]:
        raise RuntimeError("ESPN_LEAGUE_ID is not set")
    return League(
        league_id=int(cfg["league_id"]),
        year=cfg["year"],
        espn_s2=cfg["espn_s2"],
        swid=cfg["swid"],
    )


# ESPN's injuryStatus carries these as its "healthy" defaults (ACTIVE for
# players, NORMAL for D/ST units) rather than leaving the field blank, so they
# have to be filtered out here to keep injury_status meaning "actually hurt."
_NON_INJURY_STATUSES = {"ACTIVE", "NORMAL"}


def _to_player(p, byes: dict[str, int] | None = None) -> Player:
    pos = Position.normalize(getattr(p, "position", "") or "")
    injury = (getattr(p, "injuryStatus", "") or "").title().replace("_", " ")
    if injury.upper() in _NON_INJURY_STATUSES:
        injury = ""
    nfl_team = getattr(p, "proTeam", "") or ""
    return Player(
        id=str(getattr(p, "playerId", getattr(p, "name", ""))),
        name=getattr(p, "name", "unknown"),
        position=pos,
        nfl_team=nfl_team,
        projected_points=getattr(p, "projected_total_points", None),
        percent_rostered=getattr(p, "percent_owned", None),
        overall_rank=_espn_rank(p),
        injury_status=injury,
        bye_week=(byes or {}).get(nfl_team),
    )


def _bye_weeks_by_team(league: League) -> dict[str, int]:
    """Each NFL team's bye week this season, keyed by ESPN's team
    abbreviation (matches ``Player.nfl_team``). One API call, independent of
    the target week -- a team has exactly one bye for the whole season."""
    data = league.espn_request.get_pro_schedule()
    byes: dict[str, int] = {}
    for team in data.get("settings", {}).get("proTeams", []):
        if team.get("id") == 0:
            continue
        abbrev = team.get("abbrev")
        games_by_week = team.get("proGamesByScoringPeriod", {})
        if not abbrev:
            continue
        for week in range(1, 19):
            if not games_by_week.get(str(week)):
                byes[abbrev] = week
                break
    return byes


def _espn_rank(p) -> int | None:
    ranks = getattr(p, "posRank", None)
    if isinstance(ranks, int):
        return ranks
    return None


def _roster_settings(league: League) -> RosterSettings:
    """Read starting-lineup requirements from the league's slot counts."""
    settings = RosterSettings.standard()
    slotcounts = getattr(getattr(league, "settings", None), "position_slot_counts", None)
    if not slotcounts:
        return settings
    # espn-api exposes counts keyed by position abbreviation strings.
    mapping = {
        "QB": Position.QB,
        "RB": Position.RB,
        "WR": Position.WR,
        "TE": Position.TE,
        "K": Position.K,
        "D/ST": Position.DST,
    }
    new_slots = {}
    for label, count in slotcounts.items():
        pos = mapping.get(label)
        if pos and count:
            new_slots[pos] = int(count)
    if new_slots:
        settings.slots = new_slots
    settings.flex = int(slotcounts.get("RB/WR/TE", slotcounts.get("FLEX", 1)) or 0)
    settings.superflex = int(slotcounts.get("OP", 0) or 0)
    settings.bench = int(slotcounts.get("BE", slotcounts.get("BN", 6)) or 6)
    return settings


def get_draft_state() -> DraftState:
    league = _connect()
    cfg = _config()
    settings = _roster_settings(league)

    picks: list[DraftPick] = []
    drafted_ids: set[str] = set()
    # espn-api's league.draft is populated by _fetch_draft(), which bails out
    # entirely unless draftDetail.drafted is true — and ESPN only sets that
    # once the WHOLE draft is complete, not while it's in progress. Read the
    # raw draft payload directly so in-progress picks show up live.
    raw_picks = (
        league.espn_request.get_league_draft().get("draftDetail", {}).get("picks", [])
    )
    for pk in raw_picks:
        player_id = pk.get("playerId", -1)
        if player_id is None or player_id == -1:
            continue  # unfilled pick slot
        player = Player(
            id=str(player_id),
            name=league.player_map.get(player_id, f"Player {player_id}"),
            position=None,
            nfl_team="",
        )
        team_id = str(pk.get("teamId", ""))
        overall = pk.get("overallPickNumber") or len(picks) + 1
        picks.append(
            DraftPick(
                overall=overall,
                round=pk.get("roundId", 0),
                team_id=team_id,
                player=player,
                cost=int(pk["bidAmount"]) if pk.get("bidAmount") else None,
            )
        )
        drafted_ids.add(player.id)

    # Available pool = free agents (large size to cover an early draft board).
    available: list[Player] = []
    try:
        for p in league.free_agents(size=300):
            pl = _to_player(p)
            if pl.id not in drafted_ids:
                available.append(pl)
    except Exception:
        # Before/around draft time free_agents can be empty; fall back to players.
        pass

    # Detect an auction from the presence of any winning bid. Fall back to the
    # league setting if espn-api exposes it.
    is_auction = any(pk.cost for pk in picks)
    draft_type = str(getattr(league.settings, "draft_type", "") or "").upper()
    if "AUCTION" in draft_type:
        is_auction = True

    # espn-api's Settings wrapper doesn't parse draftSettings at all (only
    # keeperCount), so before any bid has posted the checks above always miss
    # a real auction league and silently fall back to snake-style advice. Ask
    # the raw league payload directly, which does carry draftSettings.type.
    raw_budget: int | None = None
    try:
        raw_draft = league.espn_request.get_league().get("settings", {}).get("draftSettings", {})
        if str(raw_draft.get("type", "")).upper() == "AUCTION":
            is_auction = True
        raw_budget = raw_draft.get("auctionBudget") or None
    except Exception:
        pass

    draft_slot = os.environ.get("ESPN_DRAFT_SLOT")
    budget = raw_budget or int(os.environ.get("ESPN_AUCTION_BUDGET", "200"))
    return DraftState(
        settings=settings,
        picks=picks,
        available=available,
        my_team_id=cfg.get("team_id") or "",
        my_draft_slot=int(draft_slot) if draft_slot else None,
        num_teams=getattr(league.settings, "team_count", 0),
        draft_format=DraftFormat.AUCTION if is_auction else DraftFormat.SNAKE,
        budget=budget,
    )


def get_available_players(position: str | None = None, limit: int = 50) -> list[Player]:
    league = _connect()
    players = [_to_player(p) for p in league.free_agents(size=max(limit * 3, 100))]
    if position:
        want = Position.normalize(position)
        players = [p for p in players if p.position == want]
    players.sort(
        key=lambda p: (p.projected_points is None, -(p.projected_points or 0))
    )
    return players[:limit]


def get_roster_settings() -> RosterSettings:
    return _roster_settings(_connect())


def get_current_roster() -> tuple[list[Player], RosterSettings, int]:
    """Your current roster (live team state, not draft picks), the league's
    roster settings, and the number of teams -- everything the waiver-wire
    advisor needs."""
    league = _connect()
    cfg = _config()
    team_id = cfg.get("team_id")
    if not team_id:
        raise RuntimeError("ESPN_TEAM_ID is not set")
    team = next((t for t in league.teams if str(t.team_id) == str(team_id)), None)
    if team is None:
        raise RuntimeError(f"No ESPN team found with id {team_id}")
    roster = [_to_player(p) for p in team.roster]
    settings = _roster_settings(league)
    num_teams = getattr(league.settings, "team_count", 0)
    return roster, settings, num_teams


def _to_weekly_result(bp) -> WeeklyPlayerResult:
    pos = Position.normalize(getattr(bp, "position", "") or "")
    player = Player(
        id=str(getattr(bp, "playerId", getattr(bp, "name", ""))),
        name=getattr(bp, "name", "unknown"),
        position=pos,
        nfl_team=getattr(bp, "proTeam", "") or "",
    )
    return WeeklyPlayerResult(
        player=player,
        slot=getattr(bp, "slot_position", "BE") or "BE",
        points=round(getattr(bp, "points", 0) or 0, 2),
        projected_points=round(getattr(bp, "projected_points", 0) or 0, 2),
    )


def _box_side_to_recap(week: int, box, side: str) -> WeeklyRecap | None:
    """Build one team's WeeklyRecap from one side ("home" or "away") of a
    ``BoxScore``. ``league.box_scores()`` resolves each side's team id to the
    actual ``Team`` object; either side is None on a bye week."""
    team = getattr(box, f"{side}_team")
    if team is None:
        return None
    opp_side = "away" if side == "home" else "home"
    opp = getattr(box, f"{opp_side}_team")
    return WeeklyRecap(
        week=week,
        team_name=team.team_name,
        score=getattr(box, f"{side}_score"),
        opponent_name=opp.team_name if opp is not None else "BYE",
        opponent_score=getattr(box, f"{opp_side}_score"),
        results=[_to_weekly_result(p) for p in getattr(box, f"{side}_lineup")],
    )


def get_weekly_recap(week: int | None = None) -> WeeklyRecap:
    """Your team's matchup and full box score (starters + bench) for a given
    week. Defaults to the most recently completed week."""
    league = _connect()
    cfg = _config()
    team_id = cfg.get("team_id")
    if not team_id:
        raise RuntimeError("ESPN_TEAM_ID is not set")
    target_week = week or max(league.current_week - 1, 1)
    for box in league.box_scores(week=target_week):
        for side in ("home", "away"):
            team = getattr(box, f"{side}_team")
            if team is not None and str(team.team_id) == str(team_id):
                recap = _box_side_to_recap(target_week, box, side)
                if recap:
                    return recap
    raise RuntimeError(f"No matchup found for team {team_id} in week {target_week}")


def _player_universe(league: League) -> dict[int, Player]:
    """playerId -> Player (with position + season projection) for everyone
    currently on a roster or in the free-agent pool. Used both to resolve
    who's named in a transaction and to value them for grading."""
    universe: dict[int, Player] = {}
    for team in league.teams:
        for p in team.roster:
            pid = getattr(p, "playerId", None)
            if pid is not None:
                universe[pid] = _to_player(p)
    try:
        for p in league.free_agents(size=500):
            pid = getattr(p, "playerId", None)
            if pid is not None:
                universe.setdefault(pid, _to_player(p))
    except Exception:
        pass
    return universe


# Waiver/free-agent transaction types that represent a manager touching
# their own roster.
_WAIVER_TXN_TYPES = {"FREEAGENT", "WAIVER", "WAIVER_ERROR"}

# How far back to look for trades. Trades don't reliably carry a usable
# scoring-period-scoped item list in ESPN's raw transaction log (a real,
# fully-executed trade can show up there as a single orphaned DROP with no
# paired ADD) so they're read from the activity feed instead, which needs a
# time window rather than a scoringPeriodId filter. A week-ish window covers
# the common case (grading last week's trades) even though it isn't scoped
# to an arbitrary historical week the way the waiver/FA lookup is.
_TRADE_LOOKBACK_DAYS = 8


def _fetch_transactions(league: League, week: int, types: set[str]) -> list[dict]:
    params = {"view": "mTransactions2", "scoringPeriodId": week}
    filters = {"transactions": {"filterType": {"value": list(types)}}}
    headers = {"x-fantasy-filter": json.dumps(filters)}
    data = league.espn_request.league_get(params=params, headers=headers)
    return data.get("transactions", [])


def _fetch_recent_trades(league: League) -> list[Transaction]:
    """Trades from the last ``_TRADE_LOOKBACK_DAYS`` days, one ``Transaction``
    per team per trade. Uses ``League.recent_activity()`` rather than the raw
    transaction log -- it resolves each side of the trade to a full player
    object directly, where the raw log frequently doesn't."""
    cutoff_ms = (time.time() - _TRADE_LOOKBACK_DAYS * 86400) * 1000
    transactions: list[Transaction] = []
    for act in league.recent_activity(size=100):
        if act.date < cutoff_ms:
            continue
        by_team: dict[int, tuple[str, list[RosterMove]]] = {}
        for team, action, player, _bid in act.actions:
            if team is None or action not in ("TRADE_SENT", "TRADE_RECEIVED"):
                continue
            move_type = "drop" if action == "TRADE_SENT" else "add"
            _, moves = by_team.setdefault(team.team_id, (team.team_name, []))
            moves.append(RosterMove(move_type, _to_player(player)))
        for team_name, moves in by_team.values():
            if moves:
                transactions.append(Transaction(team_name, "trade", moves))
    return transactions


def get_week_transactions(week: int | None = None) -> tuple[int, list[TeamTransactions]]:
    """Every team's free-agent/waiver adds and drops (paired as they
    actually happened), failed waiver claims, for a given week, plus recent
    trades (see ``_fetch_recent_trades`` -- trades use a trailing lookback
    window rather than being scoped to this exact week). Defaults to the
    most recently completed week.

    Bypasses espn-api's own ``League.transactions()`` wrapper, which raises
    on transaction types it doesn't expect to have player ``items`` (e.g.
    TRADE_UPHOLD) -- this reads the same raw payload directly instead.
    """
    league = _connect()
    target_week = week or max(league.current_week - 1, 1)
    universe = _player_universe(league)

    by_team: dict[int, TeamTransactions] = {}

    def bucket(team_id: int) -> TeamTransactions:
        if team_id not in by_team:
            team = next((t for t in league.teams if t.team_id == team_id), None)
            by_team[team_id] = TeamTransactions(
                team_name=team.team_name if team else f"Team {team_id}"
            )
        return by_team[team_id]

    def resolve(player_id) -> Player:
        cached = universe.get(player_id)
        if cached:
            return cached
        return Player(id=str(player_id), name=league.player_map.get(player_id, f"Player {player_id}"), position=None)

    for txn in _fetch_transactions(league, target_week, _WAIVER_TXN_TYPES):
        team_id = txn.get("teamId")
        if team_id is None:
            continue
        failed = txn.get("type") == "WAIVER_ERROR" or txn.get("status") != "EXECUTED"
        bid = txn.get("bidAmount") or None
        moves = [
            RosterMove("add" if item.get("type") == "ADD" else "drop", resolve(item.get("playerId")), bid)
            for item in txn.get("items", [])
            if item.get("type") in ("ADD", "DROP")
        ]
        if moves:
            tt = bucket(team_id)
            tt.transactions.append(
                Transaction(tt.team_name, "failed_waiver" if failed else "waiver", moves)
            )

    for trade in _fetch_recent_trades(league):
        team = next((t for t in league.teams if t.team_name == trade.team_name), None)
        if team is not None:
            bucket(team.team_id).transactions.append(trade)

    return target_week, sorted(by_team.values(), key=lambda tt: tt.team_name)


def get_transaction_value_levels() -> tuple[dict[Position, float], RosterSettings]:
    """Replacement-level baselines for grading transactions, computed over
    every rostered + free-agent player in the league right now."""
    league = _connect()
    settings = _roster_settings(league)
    universe = list(_player_universe(league).values())
    num_teams = getattr(league.settings, "team_count", 0) or 10
    return replacement_levels(universe, settings, num_teams), settings


def get_all_team_rosters() -> dict[str, list[Player]]:
    """Every team's current roster, keyed by team name -- used to judge
    whether a transaction filled a real need or piled onto a strength.
    Reflects today's roster, not the roster at the moment of a past
    transaction, so this is an approximation for anything but the most
    recent moves. Each player carries their season bye week, so a need
    check for a specific week can tell a full roster apart from one that's
    full on paper but has its only guy at a position on bye that week.
    """
    league = _connect()
    byes = _bye_weeks_by_team(league)
    return {t.team_name: [_to_player(p, byes) for p in t.roster] for t in league.teams}


def get_league_weekly_recaps(week: int | None = None) -> tuple[int, list[WeeklyRecap]]:
    """Every team's matchup and full box score for a given week, used to
    review the whole league's lineup decisions. Defaults to the most recently
    completed week."""
    league = _connect()
    target_week = week or max(league.current_week - 1, 1)
    recaps: list[WeeklyRecap] = []
    for box in league.box_scores(week=target_week):
        for side in ("home", "away"):
            recap = _box_side_to_recap(target_week, box, side)
            if recap:
                recaps.append(recap)
    return target_week, recaps


# ESPN brackets: a 6-team playoff gives the top 2 seeds a first-round bye;
# 4- and 8-team brackets have none. Other sizes: assume none.
_ESPN_BYES = {6: 2, 10: 6, 12: 4}


def get_playoff_inputs() -> dict:
    """Season-to-date scores and the remaining regular-season schedule, in
    the shape `fantasy_core.playoffs.playoff_odds` takes."""
    league = _connect()
    s = league.settings
    reg = s.reg_season_count
    played = min(league.current_week - 1, reg)
    teams, remaining, seen = [], [], set()
    for t in league.teams:
        teams.append({
            "name": t.team_name.strip(),
            "scores": [float(x) for x in t.scores[:played]],
            "wins": t.wins, "losses": t.losses, "ties": t.ties,
            "points_for": float(t.points_for),
            "points_against": float(t.points_against),
        })
        for i in range(played, reg):
            opp = t.schedule[i]
            key = (i, frozenset((t.team_id, opp.team_id)))
            if key not in seen:
                seen.add(key)
                remaining.append({"week": i + 1, "home": t.team_name.strip(), "away": opp.team_name.strip()})
    return {
        "platform": "espn",
        "season": league.year,
        "weeks_played": played,
        "reg_season_weeks": reg,
        "playoff_teams": s.playoff_team_count,
        "byes": _ESPN_BYES.get(s.playoff_team_count, 0),
        # League rule ESPN doesn't model: the last N spots go to the highest
        # points for among teams that missed on record.
        "points_spots": int(os.environ.get("ESPN_PLAYOFF_POINTS_SPOTS", "0")),
        "tiebreak": s.playoff_seed_tie_rule,
        "teams": teams,
        "remaining": remaining,
    }
