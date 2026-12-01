"""ESPN fantasy-football draft MCP server (stdio).

Exposes live-draft tools backed by the ESPN Fantasy API. Run locally next to
Claude; requires ESPN_LEAGUE_ID, ESPN_SEASON, and (for private leagues)
ESPN_S2 + ESPN_SWID cookies in the environment.
"""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from fantasy_core import drop_candidates as compute_drop_candidates
from fantasy_core import (
    grade_manager_week,
    grade_transaction,
    recommend,
    recommend_waivers,
    review_lineup,
)
from fantasy_core.present import (
    format_draft_summary,
    format_drop_candidates,
    format_league_lineup_report,
    format_player,
    format_recommendations,
    format_roster,
    format_tiers,
    format_waiver_targets,
    format_week_transactions,
    format_weekly_recap,
)

from fantasy_core.playoffs import format_playoff_table, playoff_odds

from . import client

mcp = FastMCP("espn-fantasy-draft")


@mcp.tool()
def draft_status() -> str:
    """Current state of the ESPN draft: pick number, your turn, your roster, and
    remaining starting-lineup needs."""
    state = client.get_draft_state()
    return format_draft_summary(state)


@mcp.tool()
def recommend_pick(strategy: str = "balanced", limit: int = 8) -> str:
    """Recommend who to draft right now from your ESPN league.

    strategy: "bpa" (best player available), "need" (weight roster holes), or
    "balanced" (default). Considers value-over-replacement, positional scarcity,
    and your current roster.
    """
    state = client.get_draft_state()
    recs = recommend(state, strategy=strategy, limit=limit)
    return format_draft_summary(state) + "\n\nRecommended picks:\n" + format_recommendations(recs)


@mcp.tool()
def best_available(position: str = "", limit: int = 15) -> str:
    """List the best available (undrafted) players, optionally filtered by
    position (QB/RB/WR/TE/K/DST)."""
    players = client.get_available_players(position=position or None, limit=limit)
    if not players:
        return "No available players found."
    return "\n".join(f"{i}. {format_player(p)}" for i, p in enumerate(players, 1))


@mcp.tool()
def position_tiers(position: str, limit: int = 60) -> str:
    """Show tier breaks (by projected points) for available players at a
    position, so you can see when a talent cliff is coming."""
    players = client.get_available_players(position=position, limit=limit)
    return format_tiers(players)


@mcp.tool()
def my_roster() -> str:
    """Your current ESPN roster (live team state, not draft picks) and
    remaining starting-lineup needs."""
    roster, settings, _ = client.get_current_roster()
    return format_roster(roster, settings)


@mcp.tool()
def waiver_targets(position: str = "", strategy: str = "balanced", limit: int = 10) -> str:
    """Recommend free agents worth adding from your ESPN league.

    strategy: "bpa" (best player available), "need" (weight roster holes), or
    "balanced" (default). Considers value-over-replacement against your
    roster, positional need, and usage trends (percent started vs percent
    rostered).
    """
    roster, settings, num_teams = client.get_current_roster()
    free_agents = client.get_available_players(position=position or None, limit=150)
    targets = recommend_waivers(
        roster,
        free_agents,
        settings,
        num_teams=num_teams or 10,
        strategy=strategy,
        limit=limit,
    )
    return format_waiver_targets(targets)


@mcp.tool()
def drop_candidates(limit: int = 5) -> str:
    """Your worst bench players -- who to cut to make room for a waiver add."""
    roster, settings, num_teams = client.get_current_roster()
    free_agents = client.get_available_players(limit=150)
    candidates = compute_drop_candidates(
        roster,
        settings,
        num_teams=num_teams or 10,
        limit=limit,
        league_pool=roster + free_agents,
    )
    return format_drop_candidates(candidates)


@mcp.tool()
def weekly_recap(week: int = 0) -> str:
    """Your matchup result and full box score for a given week, plus how your
    actual lineup compares to the best lineup your roster could have set --
    start/sit mistakes and points left on the bench.

    week: 1-based NFL week. Defaults to the most recently completed week.
    """
    recap = client.get_weekly_recap(week=week or None)
    review = review_lineup(recap.results, client.get_roster_settings())
    return format_weekly_recap(recap, review)


@mcp.tool()
def week_transactions(week: int = 0, vulgar: bool = False) -> str:
    """Every team's free-agent/waiver adds, drops, failed waiver claims, and
    trades for a given week, each graded A+ to F by net value over
    replacement (projected points gained by who was added minus projected
    points given up by who was dropped), adjusted for whether the move fit
    the team's actual roster needs -- including a real need created by a
    starter's bye week, not just season-long roster construction. Each
    grade comes with a roast-style verdict grounded in the actual numbers
    behind it.

    week: 1-based NFL week. Defaults to the most recently completed week.
    vulgar: true for profanity-laced commentary instead of clean.
    """
    target_week, teams = client.get_week_transactions(week=week or None)
    levels, settings = client.get_transaction_value_levels()
    rosters = client.get_all_team_rosters()
    grades = {
        id(tx): grade_transaction(tx, levels, rosters.get(t.team_name), settings, target_week)
        for t in teams
        for tx in t.transactions
    }
    return format_week_transactions(target_week, teams, grades, vulgar)


@mcp.tool()
def league_lineup_report(week: int = 0, vulgar: bool = False) -> str:
    """League-wide optimal-lineup report for a given week: every team's
    actual vs. best-possible lineup, who left the most points on the bench
    (the "dumbest manager"), any loss that would have been a win with better
    lineup decisions, each team's overall weekly grade (A+ to F, based on
    lineup efficiency and transaction quality), specific start/sit mistakes,
    and graded free-agent/waiver/trade moves for the week. Each grade comes
    with a roast-style verdict grounded in the actual numbers behind it.

    week: 1-based NFL week. Defaults to the most recently completed week.
    vulgar: true for profanity-laced commentary instead of clean.
    """
    target_week, recaps = client.get_league_weekly_recaps(week=week or None)
    settings = client.get_roster_settings()
    entries = [(recap, review_lineup(recap.results, settings)) for recap in recaps]
    _, teams = client.get_week_transactions(week=target_week)
    levels, _ = client.get_transaction_value_levels()
    rosters = client.get_all_team_rosters()

    transaction_grades = {
        id(tx): grade_transaction(tx, levels, rosters.get(t.team_name), settings, target_week)
        for t in teams
        for tx in t.transactions
    }
    teams_by_name = {t.team_name: t for t in teams}
    manager_grades = {}
    for recap, review in entries:
        team_txns = teams_by_name.get(recap.team_name)
        tx_grades = [transaction_grades[id(tx)] for tx in team_txns.transactions] if team_txns else []
        manager_grades[recap.team_name] = grade_manager_week(recap.team_name, review, tx_grades)

    return format_league_lineup_report(
        target_week, entries, teams, manager_grades, transaction_grades, vulgar
    )


@mcp.tool()
def playoff_picture(sims: int = 20000, points_spots: int = -1) -> str:
    """Playoff odds for every team in the league: record, points for, season
    and last-3-week scoring average, all-play record, luck, strength of the
    remaining schedule, projected final wins and seed, and the chance of
    making the playoffs (and of a first-round bye) from a Monte Carlo of the
    remaining regular season. Teams are seeded by record, then points for.

    sims: number of simulated seasons (more is smoother, slower).
    points_spots: playoff spots awarded to the highest points for among
        teams that missed on record; -1 uses ESPN_PLAYOFF_POINTS_SPOTS.
    """
    data = client.get_playoff_inputs()
    if points_spots >= 0:
        data["points_spots"] = points_spots
    odds = playoff_odds(data, sims=sims)
    head = (f"Season {data['season']}, {data['weeks_played']} of {data['reg_season_weeks']} "
            f"regular-season weeks played, {len(data['remaining'])} games left.\n\n")
    return head + format_playoff_table(odds, data["playoff_teams"], data["byes"],
                                       data["points_spots"])


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
