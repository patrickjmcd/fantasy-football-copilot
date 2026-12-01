"""Draft-intelligence: value-based drafting, tiers, roster needs, pick advice.

This is the shared "brain" both MCP servers call. It operates entirely on the
normalized models in ``models.py`` and never touches a platform API.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from .models import (
    FLEX_ELIGIBLE,
    SUPERFLEX_ELIGIBLE,
    DraftFormat,
    DraftState,
    Player,
    Position,
    RosterSettings,
    Transaction,
    WeeklyPlayerResult,
)


def _sort_key(p: Player) -> tuple:
    """Best-to-worst ordering when we have to rank a pool of players.

    Prefer projected points, then platform overall rank, then ADP. Missing
    values sort last so real data always wins.
    """
    proj = -(p.projected_points if p.projected_points is not None else -1e9)
    rank = p.overall_rank if p.overall_rank is not None else 1e9
    adp = p.adp if p.adp is not None else 1e9
    return (proj, rank, adp)


def replacement_levels(
    available: list[Player], settings: RosterSettings, num_teams: int
) -> dict[Position, float]:
    """Projected points of the "replacement" player at each position.

    Value-based drafting compares a player not to zero but to what you could get
    for free later at the same position. The replacement level is the projected
    points of the last startable player at that position across the league —
    i.e. (starting slots per team x number of teams), plus a share of flex.
    """
    by_pos: dict[Position, list[float]] = defaultdict(list)
    for p in available:
        if p.position and p.projected_points is not None:
            by_pos[p.position].append(p.projected_points)

    teams = max(num_teams, 1)
    flex_share = settings.flex + settings.superflex
    levels: dict[Position, float] = {}
    for pos, points in by_pos.items():
        points.sort(reverse=True)
        starters = settings.starters_at(pos) * teams
        # Distribute flex demand across flex-eligible positions.
        if pos in FLEX_ELIGIBLE:
            starters += int(flex_share * teams / max(len(FLEX_ELIGIBLE), 1))
        if pos in SUPERFLEX_ELIGIBLE and settings.superflex:
            starters += int(settings.superflex * teams / max(len(SUPERFLEX_ELIGIBLE), 1))
        idx = min(max(starters, 1), len(points)) - 1
        levels[pos] = points[idx]
    return levels


def value_over_replacement(
    player: Player, levels: dict[Position, float]
) -> float | None:
    if player.position is None or player.projected_points is None:
        return None
    baseline = levels.get(player.position)
    if baseline is None:
        return None
    return round(player.projected_points - baseline, 1)


def auction_values(
    pool: list[Player],
    settings: RosterSettings,
    num_teams: int,
    budget: int,
) -> dict[str, int]:
    """Par dollar values for an auction, keyed by player id.

    Classic value-based auction math: spread the league's total discretionary
    money (total budget minus a $1 minimum per roster spot) across players in
    proportion to their value over replacement. Players at or below replacement
    are worth the $1 minimum and are omitted from the returned dict.

    Should be computed once over the full pre-draft universe so values stay
    stable as players leave the board. Falls back to a rank/ADP signal when the
    pool has no projections (e.g. Yahoo).
    """
    if num_teams <= 0 or budget <= 0 or not pool:
        return {}

    has_projections = any(p.projected_points is not None for p in pool)
    levels = replacement_levels(pool, settings, num_teams) if has_projections else {}

    signals: dict[str, float] = {}
    for p in pool:
        if has_projections:
            v = value_over_replacement(p, levels)
        else:
            # Center rank value on the last starter so only startable players
            # carry positive (biddable) value.
            v = _rank_value(p) - 40.0
        if v is not None and v > 0:
            signals[p.id] = v

    total_signal = sum(signals.values())
    rosterable = num_teams * (settings.total_starters() + settings.bench)
    total_money = num_teams * budget
    discretionary = total_money - rosterable
    if total_signal <= 0 or discretionary <= 0:
        return {}

    per_unit = discretionary / total_signal
    return {pid: max(1, round(1 + sig * per_unit)) for pid, sig in signals.items()}


@dataclass
class RosterNeed:
    position: Position
    starters_required: int
    starters_filled: int

    @property
    def remaining(self) -> int:
        return max(self.starters_required - self.starters_filled, 0)


def roster_needs(roster: list[Player], settings: RosterSettings) -> list[RosterNeed]:
    """How many dedicated starting slots remain open at each position.

    This reports only the position-specific slots (2 RB, 2 WR, ...). Flex and
    superflex are a shared pool handled by ``flex_remaining`` so a single flex
    slot never gets double-counted as a need at every eligible position.
    """
    have: dict[Position, int] = defaultdict(int)
    for p in roster:
        if p.position:
            have[p.position] += 1

    needs: list[RosterNeed] = []
    for pos, required in settings.slots.items():
        needs.append(RosterNeed(pos, required, min(have[pos], required)))
    needs.sort(key=lambda n: (-n.remaining, n.position.value))
    return needs


def flex_remaining(roster: list[Player], settings: RosterSettings) -> int:
    """Unfilled flex + superflex slots after dedicated starters are seated.

    Players beyond a position's dedicated starters spill into flex; whatever
    flex capacity they don't cover is still open.
    """
    have: dict[Position, int] = defaultdict(int)
    for p in roster:
        if p.position:
            have[p.position] += 1

    spill = 0
    for pos in SUPERFLEX_ELIGIBLE:
        spill += max(have[pos] - settings.starters_at(pos), 0)
    capacity = settings.flex + settings.superflex
    return max(capacity - min(spill, capacity), 0)


@dataclass
class Recommendation:
    player: Player
    vor: float | None
    score: float
    reasons: list[str]
    # Auction only: the player's par dollar value and the most you should bid.
    auction_value: int | None = None
    suggested_max_bid: int | None = None


def recommend(
    state: DraftState,
    strategy: str = "bpa",
    limit: int = 8,
) -> list[Recommendation]:
    """Rank the best players to draft right now.

    strategy:
      - "bpa"  : best player available (value first, need as a light tiebreak)
      - "need" : weight positional need heavily
      - "balanced": split the difference (default-ish behaviour many drafters want)

    In an auction draft the returned recommendations are "who to target next,"
    each carrying a par dollar value and a suggested max bid.
    """
    settings = state.settings
    available = [p for p in state.available if p.position is not None]
    if not available:
        return []

    if state.is_auction:
        return _recommend_auction(state, strategy, limit)

    # Some platforms (notably Yahoo) hand us ADP/rank but no season point
    # projections. When the pool has no projections, value-over-replacement is
    # undefined, so we fall back to a rank/ADP-derived value so the advisor still
    # produces a sensible ordering instead of collapsing to need-only.
    has_projections = any(p.projected_points is not None for p in available)

    levels = replacement_levels(available, settings, state.num_teams or 10)
    needs = {n.position: n for n in roster_needs(state.my_roster, settings)}
    flex_open = flex_remaining(state.my_roster, settings)
    have: dict[Position, int] = defaultdict(int)
    for p in state.my_roster:
        if p.position:
            have[p.position] += 1

    # Positional scarcity: how big is the drop to the next tier at this position?
    scarcity = _scarcity_by_position(available) if has_projections else _scarcity_by_rank(available)

    need_weight = {"bpa": 0.15, "balanced": 0.5, "need": 1.0}.get(strategy, 0.5)

    recs: list[Recommendation] = []
    for p in available:
        vor = value_over_replacement(p, levels) if has_projections else None
        if vor is not None:
            base = vor
        else:
            base = _rank_value(p)
        reasons: list[str] = []

        need = needs.get(p.position)
        need_bonus = 0.0
        if need and need.remaining > 0:
            need_bonus = need.remaining * 15 * need_weight
            reasons.append(f"fills a starting {p.position.value} need")
        elif flex_open > 0 and p.position in FLEX_ELIGIBLE:
            need_bonus = 8 * need_weight  # can still start in a flex slot
            reasons.append("fills a flex slot")
        elif have.get(p.position, 0) >= settings.starters_at(p.position) + settings.flex:
            need_bonus = -20 * need_weight  # already deep here
            reasons.append(f"you're already deep at {p.position.value}")

        scarcity_bonus = scarcity.get(p.position, 0.0) * 0.5
        if scarcity_bonus > 8:
            reasons.append(f"{p.position.value} tier is about to fall off")

        if p.adp is not None and p.adp <= state.next_overall_pick - 3:
            reasons.append(f"value: ADP {p.adp:.0f}, still here at {state.next_overall_pick}")

        if p.injury_status:
            reasons.append(f"injury: {p.injury_status}")

        score = base + need_bonus + scarcity_bonus
        if vor is not None:
            reasons.insert(0, f"+{vor:.0f} pts over replacement")
        elif p.overall_rank is not None:
            reasons.insert(0, f"rank #{p.overall_rank}")
        elif p.adp is not None:
            reasons.insert(0, f"ADP {p.adp:.0f}")
        recs.append(Recommendation(p, vor, round(score, 1), reasons))

    recs.sort(key=lambda r: r.score, reverse=True)
    return recs[:limit]


def _recommend_auction(
    state: DraftState, strategy: str, limit: int
) -> list[Recommendation]:
    """Auction targets: par dollar value plus a suggested max bid.

    The suggested max bid starts from the player's par value, adds a small
    premium for positions you still need to start, and is always capped by what
    you can actually spend while keeping $1 for every other open roster spot.
    """
    settings = state.settings
    # Value the full known universe (available + already-rostered) so par values
    # don't inflate as players leave the board.
    universe = list(state.available) + [p.player for p in state.picks]
    values = auction_values(universe, settings, state.num_teams or 10, state.budget)

    needs = {n.position: n for n in roster_needs(state.my_roster, settings)}
    flex_open = flex_remaining(state.my_roster, settings)
    my_max = state.max_bid(state.my_team_id)
    my_remaining = state.budget_remaining(state.my_team_id)
    open_slots = state.open_roster_slots(state.my_team_id)

    need_weight = {"bpa": 0.1, "balanced": 0.35, "need": 0.7}.get(strategy, 0.35)

    recs: list[Recommendation] = []
    for p in state.available:
        if p.position is None:
            continue
        par = values.get(p.id, 1)
        reasons = [f"par ${par}"]

        premium = 0
        need = needs.get(p.position)
        if need and need.remaining > 0:
            premium = round(par * 0.25 * need_weight) + 1
            reasons.append(f"fills a starting {p.position.value} need")
        elif flex_open > 0 and p.position in FLEX_ELIGIBLE:
            premium = round(par * 0.1 * need_weight)
            reasons.append("fills a flex slot")
        elif p.position in needs and need and need.remaining == 0:
            reasons.append(f"depth at {p.position.value}")

        target_bid = par + premium
        capped = min(target_bid, my_max)
        if capped < target_bid:
            reasons.append(f"capped by your budget (max ${my_max})")
        reasons.append(f"bid up to ${capped}")

        # Score targets by par value, nudged by need, so the list is "who matters."
        score = par + premium * 2
        recs.append(
            Recommendation(
                player=p,
                vor=None,
                score=float(round(score, 1)),
                reasons=reasons,
                auction_value=par,
                suggested_max_bid=capped,
            )
        )

    recs.sort(key=lambda r: r.score, reverse=True)
    # Annotate the top rec with overall budget context.
    if recs:
        recs[0].reasons.append(
            f"you have ${my_remaining} for {open_slots} slots (max bid ${my_max})"
        )
    return recs[:limit]


@dataclass
class WaiverTarget:
    player: Player
    score: float
    reasons: list[str]
    # Only set when the caller passes a faab_budget (leagues on waiver
    # priority rather than FAAB have nothing meaningful to put here).
    suggested_faab: int | None = None


def recommend_waivers(
    roster: list[Player],
    free_agents: list[Player],
    settings: RosterSettings,
    num_teams: int = 10,
    strategy: str = "balanced",
    faab_budget: int | None = None,
    limit: int = 10,
) -> list[WaiverTarget]:
    """Rank free agents worth picking up, given your current roster.

    strategy: "bpa" (best player available), "need" (weight roster holes), or
    "balanced" (default) — same semantics as ``recommend``.
    """
    candidates = [p for p in free_agents if p.position is not None]
    if not candidates:
        return []

    has_projections = any(p.projected_points is not None for p in candidates)
    # Value against the full universe (roster + free agents) so replacement
    # level isn't skewed by only looking at the shallow free-agent pool.
    levels = (
        replacement_levels(roster + candidates, settings, num_teams or 10)
        if has_projections
        else {}
    )

    needs = {n.position: n for n in roster_needs(roster, settings)}
    flex_open = flex_remaining(roster, settings)
    have: dict[Position, int] = defaultdict(int)
    for p in roster:
        if p.position:
            have[p.position] += 1

    need_weight = {"bpa": 0.15, "balanced": 0.5, "need": 1.0}.get(strategy, 0.5)
    # A flat penalty for an already-saturated position gets swamped by raw
    # VOR for positions that score a lot in absolute terms (QB, in standard
    # scoring, especially) -- a backup QB's VOR can be 100+ pts even though
    # you can't start a third one. Scale the penalty off the player's own
    # value instead of a fixed constant so it actually suppresses adds you
    # have no roster spot for, proportional to strategy.
    deep_penalty_frac = {"bpa": 0.1, "balanced": 0.4, "need": 0.75}.get(strategy, 0.4)

    targets: list[WaiverTarget] = []
    for p in candidates:
        vor = value_over_replacement(p, levels) if has_projections else None
        base = vor if vor is not None else _rank_value(p)
        reasons: list[str] = []

        need = needs.get(p.position)
        need_bonus = 0.0
        if need and need.remaining > 0:
            need_bonus = need.remaining * 15 * need_weight
            reasons.append(f"fills a starting {p.position.value} need")
        elif flex_open > 0 and p.position in FLEX_ELIGIBLE:
            need_bonus = 8 * need_weight
            reasons.append("fills a flex slot")
        else:
            # Flex/superflex capacity only widens the "deep" threshold for
            # positions that can actually fill those slots -- a flex count
            # bloating QB's threshold in a non-superflex league is how a
            # roster with 2 QBs in a 1-QB league still read as "not deep."
            extra_capacity = 0
            if p.position in FLEX_ELIGIBLE:
                extra_capacity += settings.flex
            if p.position in SUPERFLEX_ELIGIBLE:
                extra_capacity += settings.superflex
            if have.get(p.position, 0) >= settings.starters_at(p.position) + extra_capacity:
                need_bonus = -max(base, 0.0) * deep_penalty_frac
                reasons.append(f"you're already deep at {p.position.value}")

        # Usage trending up faster than rostership is a leading indicator.
        trend_bonus = 0.0
        if p.percent_started is not None and p.percent_rostered is not None:
            trend = p.percent_started - p.percent_rostered
            if trend > 10:
                trend_bonus = min(trend, 40) * 0.4
                reasons.append(
                    f"usage trending up ({p.percent_started:.0f}% started vs "
                    f"{p.percent_rostered:.0f}% rostered)"
                )

        gem_bonus = 0.0
        if p.percent_rostered is not None and p.percent_rostered < 30 and base > 0:
            gem_bonus = 6.0
            reasons.append("low-owned with real value")

        if p.injury_status:
            reasons.append(f"injury: {p.injury_status}")

        score = base + need_bonus + trend_bonus + gem_bonus
        if vor is not None:
            reasons.insert(0, f"+{vor:.0f} pts over replacement")
        elif p.overall_rank is not None:
            reasons.insert(0, f"rank #{p.overall_rank}")
        elif p.adp is not None:
            reasons.insert(0, f"ADP {p.adp:.0f}")

        suggested_faab = None
        if faab_budget:
            pct = 0.02 + max(score, 0.0) * 0.004 + (0.03 if need_bonus > 0 else 0.0)
            suggested_faab = max(0, min(faab_budget, round(faab_budget * pct)))

        targets.append(WaiverTarget(p, round(score, 1), reasons, suggested_faab))

    targets.sort(key=lambda t: t.score, reverse=True)
    return targets[:limit]


@dataclass
class DropCandidate:
    player: Player
    reasons: list[str]


# Injury designations that don't warrant treating a player as a drop risk.
_HEALTHY_STATUSES = {"", "ACTIVE", "Q", "QUESTIONABLE"}


def drop_candidates(
    roster: list[Player],
    settings: RosterSettings,
    num_teams: int = 10,
    limit: int = 5,
    league_pool: list[Player] | None = None,
) -> list[DropCandidate]:
    """Worst players on your roster, lowest value first — who to cut for a
    waiver add.

    ``league_pool`` should be the roster plus a sample of free agents when
    available. Replacement level needs a realistic pool per position — with
    only your roster (2-6 players per position) the "replacement" degenerates
    to roughly your own worst player at that position, and every VOR comes
    out near zero. Defaults to the roster alone if omitted.
    """
    if not roster:
        return []

    pool = league_pool if league_pool is not None else roster
    has_projections = any(p.projected_points is not None for p in pool)
    levels = replacement_levels(pool, settings, num_teams or 10) if has_projections else {}

    scored: list[tuple[float, DropCandidate]] = []
    for p in roster:
        vor = value_over_replacement(p, levels) if has_projections else None
        base = vor if vor is not None else _rank_value(p)
        reasons: list[str] = []

        injured = bool(p.injury_status) and p.injury_status.upper() not in _HEALTHY_STATUSES
        if injured:
            reasons.append(f"injury: {p.injury_status}")
            base -= 25

        if vor is not None:
            reasons.append(f"{vor:+.0f} pts over replacement")
        elif p.overall_rank is not None:
            reasons.append(f"rank #{p.overall_rank}")

        if not reasons:
            reasons.append("lowest value on your roster")

        scored.append((base, DropCandidate(p, reasons)))

    scored.sort(key=lambda t: t[0])
    return [dc for _, dc in scored[:limit]]


def _scarcity_by_position(available: list[Player]) -> dict[Position, float]:
    """Estimate the projected-point drop between the next player and the one a
    round-ish later at each position. Bigger drop = more urgent to draft now."""
    by_pos: dict[Position, list[Player]] = defaultdict(list)
    for p in available:
        if p.position and p.projected_points is not None:
            by_pos[p.position].append(p)
    out: dict[Position, float] = {}
    for pos, players in by_pos.items():
        players.sort(key=_sort_key)
        if len(players) >= 2:
            top = players[0].projected_points or 0
            later = players[min(11, len(players) - 1)].projected_points or 0
            out[pos] = max(top - later, 0.0)
    return out


def _rank_value(p: Player) -> float:
    """A projection-free value proxy from overall rank or ADP.

    Higher is better. We invert rank/ADP onto a rough points-like scale so the
    numbers sit in the same ballpark as VOR bonuses elsewhere in the scorer.
    """
    signal = p.overall_rank if p.overall_rank is not None else p.adp
    if signal is None:
        return 0.0
    # Rank 1 -> ~100, rank 200 -> ~0, gently curved so the top of the board
    # separates more than the deep bench.
    return max(100.0 - (signal ** 0.85), 0.0)


def _scarcity_by_rank(available: list[Player]) -> dict[Position, float]:
    """Projection-free scarcity: how many quality players remain at a position.

    Fewer remaining near the top of the board => scarcer => higher urgency.
    """
    by_pos: dict[Position, list[Player]] = defaultdict(list)
    for p in available:
        if p.position:
            by_pos[p.position].append(p)
    out: dict[Position, float] = {}
    for pos, players in by_pos.items():
        players.sort(key=lambda x: (x.overall_rank or x.adp or 1e9))
        # Count how many sit in the "startable near-term" window (top ~24 overall).
        near = sum(1 for p in players[:40] if (p.overall_rank or p.adp or 999) <= 80)
        out[pos] = max(24 - near, 0) * 0.8
    return out


@dataclass
class LineupMistake:
    """A specific "should have started X instead of Y" swap.

    ``benched`` is always eligible for the slot ``started`` actually
    occupied -- a same-position swap for a dedicated slot, or any
    FLEX/SUPERFLEX-eligible player for a flex slot -- so this is a real,
    legal substitution the manager could have made, not just the two
    biggest/smallest point totals on either side of the roster.
    """

    benched: Player
    benched_points: float
    started: Player
    started_points: float
    slot: str  # the started player's platform lineup slot

    @property
    def points_lost(self) -> float:
        return round(self.benched_points - self.started_points, 1)


@dataclass
class LineupReview:
    actual_points: float
    optimal_points: float
    optimal_lineup: list[WeeklyPlayerResult]
    mistakes: list[LineupMistake]

    @property
    def points_left_on_bench(self) -> float:
        return round(self.optimal_points - self.actual_points, 1)


def _best_lineup(
    results: list[WeeklyPlayerResult], settings: RosterSettings
) -> list[WeeklyPlayerResult]:
    """The highest-scoring legal lineup obtainable from a week's full roster.

    Eligibility is nested -- a dedicated position slot's pool is a subset of
    flex's, which is a subset of superflex's -- so filling the narrowest
    slots first with the top scorers is optimal: pulling a position's best
    player out for a wider slot can only tie, never beat, backfilling that
    slot with the position's next-best player and using someone else for the
    wider slot instead.
    """
    pool = list(results)

    def take(eligible: set[Position], count: int) -> list[WeeklyPlayerResult]:
        nonlocal pool
        if count <= 0:
            return []
        chosen = sorted(
            (r for r in pool if r.player.position in eligible),
            key=lambda r: r.points,
            reverse=True,
        )[:count]
        chosen_ids = {id(r) for r in chosen}
        pool = [r for r in pool if id(r) not in chosen_ids]
        return chosen

    lineup: list[WeeklyPlayerResult] = []
    for pos, count in settings.slots.items():
        lineup.extend(take({pos}, count))
    lineup.extend(take(FLEX_ELIGIBLE, settings.flex))
    lineup.extend(take(SUPERFLEX_ELIGIBLE, settings.superflex))
    return lineup


def _categorize_by_slot(
    results: list[WeeklyPlayerResult], settings: RosterSettings
) -> dict[int, Position | str]:
    """Assign each player in a starting lineup to the slot category they
    fill -- a dedicated ``Position``, or the string "FLEX"/"SUPERFLEX" --
    using the same greedy, points-first fill order as ``_best_lineup``.
    ``review_lineup`` uses this to know exactly which positions could have
    legally occupied a given started player's slot.
    """
    pool = list(results)
    categories: dict[int, Position | str] = {}

    def take(eligible: set[Position], count: int, label: Position | str) -> None:
        nonlocal pool
        if count <= 0:
            return
        chosen = sorted(
            (r for r in pool if r.player.position in eligible),
            key=lambda r: r.points,
            reverse=True,
        )[:count]
        for r in chosen:
            categories[id(r)] = label
        chosen_ids = {id(r) for r in chosen}
        pool = [r for r in pool if id(r) not in chosen_ids]

    for pos, count in settings.slots.items():
        take({pos}, count, pos)
    take(FLEX_ELIGIBLE, settings.flex, "FLEX")
    take(SUPERFLEX_ELIGIBLE, settings.superflex, "SUPERFLEX")
    return categories


def _eligible_for_slot(label: Position | str) -> set[Position]:
    if label == "SUPERFLEX":
        return SUPERFLEX_ELIGIBLE
    if label == "FLEX":
        return FLEX_ELIGIBLE
    return {label}


def review_lineup(
    results: list[WeeklyPlayerResult], settings: RosterSettings
) -> LineupReview:
    """Compare a scored week's actual lineup to the best lineup obtainable
    from the same roster, and call out specific start/sit mistakes.

    Each mistake pairs a started player with a benched one who was actually
    eligible for the slot he occupied -- a same-position swap for a
    dedicated slot, any FLEX-eligible player for a flex slot -- never an
    incompatible position that merely scored more. Matching processes the
    narrowest slots (dedicated positions) before the wider ones (FLEX, then
    SUPERFLEX), the same order ``_best_lineup`` fills them in, so a
    dedicated slot's only possible replacements are claimed before a wider
    slot's replacement pool competes for the same players -- this also
    correctly handles a "cascade" (a strong add bumps the incumbent from a
    dedicated slot into flex, which in turn bumps a different position out
    of the lineup entirely).
    """
    actual = [r for r in results if r.started]
    optimal = _best_lineup(results, settings)

    actual_points = round(sum(r.points for r in actual), 1)
    optimal_points = round(sum(r.points for r in optimal), 1)

    started_ids = {r.player.id for r in actual}
    optimal_ids = {r.player.id for r in optimal}
    actual_categories = _categorize_by_slot(actual, settings)

    # Started players who don't belong in the optimal lineup at all, and
    # benched players the optimal lineup adds in their place.
    leaving = [r for r in actual if r.player.id not in optimal_ids]
    arriving = [r for r in optimal if r.player.id not in started_ids]

    slot_order = {pos: 0 for pos in settings.slots}
    slot_order["FLEX"] = 1
    slot_order["SUPERFLEX"] = 2
    leaving.sort(key=lambda r: (slot_order.get(actual_categories.get(id(r)), 1), r.points))
    pool = sorted(arriving, key=lambda r: r.points, reverse=True)

    mistakes: list[LineupMistake] = []
    for s in leaving:
        eligible = _eligible_for_slot(actual_categories.get(id(s), "FLEX"))
        match = next((r for r in pool if r.player.position in eligible), None)
        if match is None:
            continue
        pool.remove(match)
        mistakes.append(
            LineupMistake(
                benched=match.player,
                benched_points=match.points,
                started=s.player,
                started_points=s.points,
                slot=s.slot,
            )
        )

    mistakes.sort(key=lambda m: m.points_lost, reverse=True)
    return LineupReview(actual_points, optimal_points, optimal, mistakes)


@dataclass
class TransactionGrade:
    transaction: Transaction
    score: float  # net points over replacement gained by the swap
    letter: str
    reasons: list[str]


# Net value-over-replacement (added minus dropped, in projected season
# points) mapped to a letter grade. Calibrated so a clear upgrade at a
# thin position (roughly a tier jump) earns an A, a lateral move is a C,
# and giving up real value for nothing is an F.
_TRANSACTION_GRADE_BANDS = [
    (15.0, "A+"),
    (8.0, "A"),
    (3.0, "B"),
    (-3.0, "C"),
    (-8.0, "D"),
]


def _letter_for_bands(score: float, bands: list[tuple[float, str]]) -> str:
    for threshold, letter in bands:
        if score >= threshold:
            return letter
    return "F"


# K/DST are legitimately streamed week to week for matchup, a skill-neutral
# strategy a season-long VOR number can't see -- it only knows "backup
# kicker," not "this week's good matchup." Their VOR swing is damped rather
# than dropped, so a real upgrade still counts for something but a
# same-tier stream doesn't get judged like a real roster investment.
_STREAMING_POSITIONS = {Position.K, Position.DST}
_STREAMING_DAMPENING = 0.2

# FAAB bid efficiency, as a fraction of the added player's own VOR, mapped
# to a points-equivalent nudge on the transaction's grade. A bid well under
# fair value is a steal; well over is a panic bid; any real money on a
# below-replacement player is a bid wasted regardless of size.
_FAAB_FAIR_VALUE_RATE = 0.75  # rough $ per VOR point a "fair" bid pays
_FAAB_STEAL_BONUS = 2.0
_FAAB_OVERPAY_PENALTY = -3.0
_FAAB_WASTED_PENALTY = -4.0


def _leg_vor(player: Player, levels: dict[Position, float]) -> float | None:
    vor = value_over_replacement(player, levels)
    if vor is not None and player.position in _STREAMING_POSITIONS:
        vor = round(vor * _STREAMING_DAMPENING, 1)
    return vor


def _faab_adjustment(bid_amount: int | None, vor: float | None, player_name: str) -> tuple[float, str | None]:
    """How well a FAAB bid matched the value it bought. Only meaningful when
    there was an actual competitive bid -- a $0 free-agent pickup (no
    waiver competition) has nothing to judge."""
    if not bid_amount or vor is None:
        return 0.0, None
    if vor <= 0:
        if bid_amount <= 1:
            # A minimum-bid flier costs next to nothing -- no extra penalty
            # on top of the VOR it already didn't earn.
            return 0.0, None
        return _FAAB_WASTED_PENALTY, f"spent ${bid_amount} FAAB on {player_name}, a below-replacement player"
    fair_bid = max(1, round(vor * _FAAB_FAIR_VALUE_RATE))
    if bid_amount <= fair_bid * 0.5:
        return _FAAB_STEAL_BONUS, f"stole {player_name} for ${bid_amount} (~${fair_bid} fair value)"
    if bid_amount > fair_bid * 1.5:
        return _FAAB_OVERPAY_PENALTY, f"overpaid ${bid_amount} for {player_name} (~${fair_bid} fair value)"
    return 0.0, None


# A team's fit with its own roster construction, as a small points-equivalent
# nudge on top of raw value -- filling a real starting hole earns a bonus
# even for a modest player; piling onto a position you're already several
# deep at gets discounted even for a good one. Roughly a third of a typical
# tier jump, so it can tip a close grade but won't override real value.
_NEED_FILL_BONUS = 4.0
_FLEX_FILL_BONUS = 2.0
_ALREADY_DEEP_PENALTY = -3.0
_CREATES_HOLE_PENALTY = -4.0
_SURPLUS_CUT_BONUS = 1.0


def _flex_capacity(position: Position, settings: RosterSettings) -> int:
    capacity = 0
    if position in FLEX_ELIGIBLE:
        capacity += settings.flex
    if position in SUPERFLEX_ELIGIBLE:
        capacity += settings.superflex
    return capacity


def _startable_count(roster: list[Player], position: Position, week: int | None) -> int:
    """How many rostered players at this position could actually start this
    week. A player on a bye still occupies the roster spot but can't play,
    so they don't count toward covering that week's starting need."""
    return sum(
        1
        for p in roster
        if p.position == position and not (week is not None and p.bye_week == week)
    )


def _need_adjustment(
    player: Player,
    is_add: bool,
    roster: list[Player],
    settings: RosterSettings,
    week: int | None = None,
) -> tuple[float, str | None]:
    """How well an add or drop fits the team's actual roster construction,
    judged against its current roster (an approximation for a past
    transaction -- the roster may have moved on since). When ``week`` is
    given, a position's rostered count only counts players who could
    actually start that week -- a lone backup on bye leaves a real hole even
    though the roster looks full on paper.
    """
    if player.position is None:
        return 0.0, None

    have = _startable_count(roster, player.position, week)
    required = settings.starters_at(player.position)
    thin = have < required
    capacity = required + _flex_capacity(player.position, settings)
    bye_driven = thin and week is not None and any(
        p.position == player.position and p.bye_week == week for p in roster
    )
    bye_note = " (bye week)" if bye_driven else ""

    if is_add:
        if thin:
            return _NEED_FILL_BONUS, f"fills a starting {player.position.value} need{bye_note}"
        if flex_remaining(roster, settings) > 0 and player.position in FLEX_ELIGIBLE:
            return _FLEX_FILL_BONUS, "fills a flex slot"
        if have > capacity:
            return _ALREADY_DEEP_PENALTY, f"already deep at {player.position.value}"
        return 0.0, None

    # drop
    if thin:
        return _CREATES_HOLE_PENALTY, f"created a hole at {player.position.value}{bye_note}"
    if have > capacity:
        return _SURPLUS_CUT_BONUS, f"reasonable cut -- deep at {player.position.value}"
    return 0.0, None


def grade_transaction(
    transaction: Transaction,
    levels: dict[Position, float],
    roster: list[Player] | None = None,
    settings: RosterSettings | None = None,
    week: int | None = None,
) -> TransactionGrade:
    """Grade one waiver/free-agent/trade transaction by net value over
    replacement: the projected points of the players added minus the
    projected points of the players given up, adjusted for FAAB bid
    efficiency, with K/DST streaming judged on a damped scale. A solo add
    (open roster spot) is graded on the add alone; a solo drop, on the drop
    alone (dropping a valuable player for nothing is bad even without a
    corresponding add).

    ``roster`` and ``settings``, when given, add a roster-fit nudge: filling
    a real starting need is worth something even for a modest player, and
    piling onto a position already several deep is discounted even for a
    good one. Without them, the grade is need-blind (pure value). ``roster``
    is expected to be the team's *current* roster; adds in this transaction
    are subtracted back out and drops added back in to approximate the
    roster as it stood right before the move, so an add is judged against
    what the team needed before it happened, not after.

    ``week``, when given alongside ``roster``/``settings``, makes the need
    check bye-aware: a position with only one rostered player who's on a bye
    that week counts as a real need even though the season-long roster count
    looks fine.
    """
    if transaction.kind == "failed_waiver":
        target = transaction.moves[0].player if transaction.moves else None
        vor = _leg_vor(target, levels) if target else None
        reason = (
            f"lost the bid on a real target (+{vor:.0f} VOR) -- no penalty, but no gain either"
            if vor is not None and vor > 3
            else "failed waiver claim -- no roster impact"
        )
        return TransactionGrade(transaction, 0.0, "N/A", [reason])

    need_aware = roster is not None and settings is not None
    pre_roster = None
    if need_aware:
        added_ids = {m.player.id for m in transaction.adds}
        pre_roster = [p for p in roster if p.id not in added_ids] + [m.player for m in transaction.drops]

    reasons: list[str] = []
    added_vor = 0.0
    faab_adjustment = 0.0
    need_adjustment = 0.0
    for m in transaction.adds:
        vor = _leg_vor(m.player, levels)
        added_vor += vor or 0.0
        if vor is not None:
            reasons.append(f"+{m.player.name} ({vor:+.0f} VOR)")
        adj, note = _faab_adjustment(m.bid_amount, vor, m.player.name)
        faab_adjustment += adj
        if note:
            reasons.append(note)
        if need_aware:
            adj, note = _need_adjustment(m.player, True, pre_roster, settings, week)
            need_adjustment += adj
            if note:
                reasons.append(f"+{m.player.name}: {note}")
    dropped_vor = 0.0
    for m in transaction.drops:
        vor = _leg_vor(m.player, levels)
        dropped_vor += vor or 0.0
        if vor is not None:
            reasons.append(f"-{m.player.name} ({vor:+.0f} VOR)")
        if need_aware:
            adj, note = _need_adjustment(m.player, False, roster, settings, week)
            need_adjustment += adj
            if note:
                reasons.append(f"-{m.player.name}: {note}")

    net = round(added_vor - dropped_vor + faab_adjustment + need_adjustment, 1)
    return TransactionGrade(transaction, net, _letter_for_bands(net, _TRANSACTION_GRADE_BANDS), reasons)


@dataclass
class ManagerGrade:
    team_name: str
    letter: str
    score: float  # 0-100-ish composite
    reasons: list[str]


# Lineup efficiency (actual / optimal points, as a percent) mapped to a
# letter grade -- the dominant factor, since it's fully within a manager's
# control every single week.
_LINEUP_GRADE_BANDS = [
    (99.0, "A+"),
    (95.0, "A"),
    (90.0, "B"),
    (82.0, "C"),
    (70.0, "D"),
]

# Letter -> numeric value used only to fold transaction grades into the
# manager's overall grade (not shown to the user).
_LETTER_VALUE = {"A+": 5, "A": 4.5, "B": 3.5, "C": 2.5, "D": 1.5, "F": 0.5}


def grade_manager_week(
    team_name: str,
    review: LineupReview,
    transaction_grades: list[TransactionGrade],
) -> ManagerGrade:
    """A manager's overall grade for the week: mostly lineup efficiency
    (how close the actual lineup got to the best possible one), nudged up or
    down by how well they worked the waiver wire.
    """
    efficiency = (
        100.0 * review.actual_points / review.optimal_points
        if review.optimal_points > 0
        else 100.0
    )
    reasons = [
        f"lineup efficiency {efficiency:.0f}% ({review.actual_points:.1f}/{review.optimal_points:.1f} optimal pts)"
    ]
    if review.mistakes:
        reasons.append(
            f"{len(review.mistakes)} start/sit mistake(s), -{review.points_left_on_bench:.1f} pts"
        )

    graded = [g for g in transaction_grades if g.letter != "N/A"]
    txn_adjustment = 0.0
    if graded:
        avg_value = sum(_LETTER_VALUE[g.letter] for g in graded) / len(graded)
        # Center on C (2.5) as neutral; scale to a modest +/-6 point nudge.
        txn_adjustment = (avg_value - 2.5) * 2.4
        reasons.append(f"{len(graded)} transaction(s) graded, avg net {sum(g.score for g in graded)/len(graded):+.1f} VOR")

    composite = min(100.0, efficiency + txn_adjustment)
    letter = _letter_for_bands(composite, _LINEUP_GRADE_BANDS)
    return ManagerGrade(team_name, letter, round(composite, 1), reasons)


def tiers(players: list[Player], drop_threshold: float = 12.0) -> list[list[Player]]:
    """Group players into tiers by finding gaps in projected points.

    A new tier starts whenever projected points drop by more than
    ``drop_threshold`` from the previous player.
    """
    projected = [p for p in players if p.projected_points is not None]
    if projected:
        ranked = sorted(projected, key=_sort_key)
        result: list[list[Player]] = [[ranked[0]]]
        for prev, cur in zip(ranked, ranked[1:]):
            gap = (prev.projected_points or 0) - (cur.projected_points or 0)
            if gap > drop_threshold:
                result.append([])
            result[-1].append(cur)
        return result

    # Projection-free fallback: tier by gaps in overall rank / ADP.
    ranked = sorted(
        [p for p in players if (p.overall_rank or p.adp) is not None],
        key=lambda p: (p.overall_rank or p.adp),
    )
    if not ranked:
        return []
    rank_gap = 6  # a 6+ spot jump in rank starts a new tier
    result = [[ranked[0]]]
    for prev, cur in zip(ranked, ranked[1:]):
        pv = prev.overall_rank or prev.adp
        cv = cur.overall_rank or cur.adp
        if (cv - pv) > rank_gap:
            result.append([])
        result[-1].append(cur)
    return result
