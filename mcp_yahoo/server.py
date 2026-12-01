"""Yahoo fantasy-football draft MCP server (stdio).

Exposes live-draft tools backed by the official Yahoo Fantasy Sports API. Run
locally next to Claude. Requires a one-time OAuth bootstrap:
``python -m mcp_yahoo.auth``.
"""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from fantasy_core import drop_candidates as compute_drop_candidates
from fantasy_core import recommend, recommend_waivers
from fantasy_core.present import (
    format_draft_summary,
    format_drop_candidates,
    format_player,
    format_recommendations,
    format_roster,
    format_tiers,
    format_waiver_targets,
)

from . import client

mcp = FastMCP("yahoo-fantasy-draft")


@mcp.tool()
def draft_status() -> str:
    """Current state of the Yahoo draft: pick number, your turn, your roster, and
    remaining starting-lineup needs."""
    state = client.get_draft_state()
    return format_draft_summary(state)


@mcp.tool()
def recommend_pick(strategy: str = "balanced", limit: int = 8) -> str:
    """Recommend who to draft right now from your Yahoo league.

    strategy: "bpa" (best player available), "need" (weight roster holes), or
    "balanced" (default). Yahoo does not expose season projections, so
    recommendations are driven by preseason rank, ADP, positional scarcity, and
    your current roster.
    """
    state = client.get_draft_state()
    recs = recommend(state, strategy=strategy, limit=limit)
    return format_draft_summary(state) + "\n\nRecommended picks:\n" + format_recommendations(recs)


@mcp.tool()
def best_available(position: str = "", limit: int = 15) -> str:
    """List the best available (undrafted) players, optionally filtered by
    position (QB/RB/WR/TE/K/DST), ordered by preseason rank / ADP."""
    players = client.get_available_players(position=position or None, limit=limit)
    if not players:
        return "No available players found."
    return "\n".join(f"{i}. {format_player(p)}" for i, p in enumerate(players, 1))


@mcp.tool()
def position_tiers(position: str, limit: int = 60) -> str:
    """Show tier breaks for available players at a position (by rank/ADP gaps),
    so you can see when a talent cliff is coming."""
    players = client.get_available_players(position=position, limit=limit)
    return format_tiers(players)


@mcp.tool()
def my_roster() -> str:
    """Your current Yahoo roster (live team state, not draft picks) and
    remaining starting-lineup needs."""
    roster, settings, _ = client.get_current_roster()
    return format_roster(roster, settings)


@mcp.tool()
def waiver_targets(position: str = "", strategy: str = "balanced", limit: int = 10) -> str:
    """Recommend free agents / waiver-eligible players worth adding from your
    Yahoo league.

    strategy: "bpa" (best player available), "need" (weight roster holes), or
    "balanced" (default). Yahoo does not expose season projections, so
    recommendations fall back to preseason rank/ADP, positional need, and
    ownership trends, same as recommend_pick during a draft.
    """
    roster, settings, num_teams = client.get_current_roster()
    free_agents = client.get_current_free_agents(position=position or None, limit=150)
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
    free_agents = client.get_current_free_agents(limit=150)
    candidates = compute_drop_candidates(
        roster,
        settings,
        num_teams=num_teams or 10,
        limit=limit,
        league_pool=roster + free_agents,
    )
    return format_drop_candidates(candidates)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
