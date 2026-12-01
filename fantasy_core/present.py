"""Human-readable formatting of draft state and advice.

Shared by both MCP servers so Yahoo and ESPN output read identically. MCP tools
return text to Claude, so these produce compact, scannable strings.
"""

from __future__ import annotations

from .advisor import (
    DropCandidate,
    LineupReview,
    ManagerGrade,
    Recommendation,
    TransactionGrade,
    WaiverTarget,
    roster_needs,
    tiers,
)
from .models import DraftState, Player, RosterSettings, TeamTransactions, WeeklyRecap


def format_player(p: Player) -> str:
    bits = [p.name]
    if p.position:
        bits.append(p.position.value)
    if p.nfl_team:
        bits.append(p.nfl_team)
    tail = []
    if p.projected_points is not None:
        tail.append(f"proj {p.projected_points:.0f}")
    if p.adp is not None:
        tail.append(f"ADP {p.adp:.0f}")
    if p.percent_rostered is not None:
        tail.append(f"{p.percent_rostered:.0f}% rost")
    if p.injury_status:
        tail.append(p.injury_status)
    line = " ".join(bits)
    if tail:
        line += "  (" + ", ".join(tail) + ")"
    return line


def format_recommendations(recs: list[Recommendation]) -> str:
    if not recs:
        return "No available players to recommend (draft pool empty or not yet loaded)."
    lines = []
    for i, r in enumerate(recs, 1):
        head = f"{i}. {format_player(r.player)}"
        if r.suggested_max_bid is not None:
            head += f"  -> bid up to ${r.suggested_max_bid}"
        lines.append(head)
        if r.reasons:
            lines.append("     " + "; ".join(r.reasons))
    return "\n".join(lines)


def format_draft_summary(state: DraftState) -> str:
    lines = []
    if state.is_auction:
        spent = state.budget_spent(state.my_team_id)
        remaining = state.budget_remaining(state.my_team_id)
        open_slots = state.open_roster_slots(state.my_team_id)
        lines.append(f"Auction draft. {len(state.picks)} players rostered so far.")
        lines.append(
            f"Your budget: ${remaining} left of ${state.budget} "
            f"(spent ${spent}), {open_slots} roster spots open, "
            f"max bid ${state.max_bid(state.my_team_id)}."
        )
    else:
        lines.append(f"Pick #{state.next_overall_pick} of the draft.")
        if state.num_teams:
            wait = state.picks_until_my_turn()
            if wait == 0:
                lines.append("You are ON THE CLOCK.")
            elif wait is not None:
                lines.append(f"{wait} pick(s) until your turn.")
    roster = state.my_roster
    if roster:
        lines.append("\nYour roster:")
        # In an auction, show what you paid for each player.
        cost_by_pid = {
            pk.player.id: pk.cost
            for pk in state.picks
            if pk.team_id == state.my_team_id and pk.cost is not None
        }
        for p in roster:
            line = "  - " + format_player(p)
            if state.is_auction and cost_by_pid.get(p.id) is not None:
                line += f"  [${cost_by_pid[p.id]}]"
            lines.append(line)
    needs = [n for n in roster_needs(roster, state.settings) if n.remaining > 0]
    if needs:
        lines.append(
            "\nStarting needs: "
            + ", ".join(f"{n.position.value} x{n.remaining}" for n in needs)
        )
    return "\n".join(lines)


def format_roster(roster: list[Player], settings: RosterSettings) -> str:
    if not roster:
        return "Roster is empty."
    lines = ["Your roster:"]
    for p in roster:
        lines.append("  - " + format_player(p))
    needs = [n for n in roster_needs(roster, settings) if n.remaining > 0]
    if needs:
        lines.append(
            "\nStarting needs: "
            + ", ".join(f"{n.position.value} x{n.remaining}" for n in needs)
        )
    return "\n".join(lines)


def format_waiver_targets(targets: list[WaiverTarget]) -> str:
    if not targets:
        return "No waiver targets found."
    lines = []
    for i, t in enumerate(targets, 1):
        head = f"{i}. {format_player(t.player)}"
        if t.suggested_faab is not None:
            head += f"  -> bid ${t.suggested_faab} FAAB"
        lines.append(head)
        if t.reasons:
            lines.append("     " + "; ".join(t.reasons))
    return "\n".join(lines)


def format_drop_candidates(candidates: list[DropCandidate]) -> str:
    if not candidates:
        return "No drop candidates -- roster looks fine."
    lines = []
    for i, c in enumerate(candidates, 1):
        lines.append(f"{i}. {format_player(c.player)}")
        if c.reasons:
            lines.append("     " + "; ".join(c.reasons))
    return "\n".join(lines)


def format_weekly_recap(recap: WeeklyRecap, review: LineupReview) -> str:
    result = "WON" if recap.won else "LOST"
    lines = [
        f"Week {recap.week}: {result} {recap.score:.1f} - {recap.opponent_score:.1f} "
        f"vs {recap.opponent_name}"
    ]

    lines.append(f"\nStarters ({review.actual_points:.1f} pts):")
    for r in recap.starters:
        lines.append(
            f"  - [{r.slot}] {format_player(r.player)}  "
            f"{r.points:.1f} pts (proj {r.projected_points:.1f})"
        )

    bench = recap.bench
    if bench:
        bench_pts = sum(r.points for r in bench)
        lines.append(f"\nBench ({bench_pts:.1f} pts):")
        for r in bench:
            lines.append(f"  - {format_player(r.player)}  {r.points:.1f} pts")

    if review.points_left_on_bench > 0.05:
        lines.append(
            f"\nOptimal lineup would have scored {review.optimal_points:.1f} pts "
            f"-- you left {review.points_left_on_bench:.1f} points on the bench."
        )
        if review.mistakes:
            lines.append("Start/sit mistakes:")
            for m in review.mistakes:
                lines.append(
                    f"  - Started {m.started.name} ({m.started_points:.1f}) over "
                    f"{m.benched.name} ({m.benched_points:.1f}), who was on your bench "
                    f"[-{m.points_lost:.1f} pts]"
                )
    else:
        lines.append("\nYou set the optimal lineup this week.")

    return "\n".join(lines)


def _p(clean: str, vulgar_text: str, vulgar: bool) -> str:
    return vulgar_text if vulgar else clean


def _transaction_roast(grade: TransactionGrade, vulgar: bool = False) -> str:
    """A grade-driven verdict on a transaction, grounded in the actual
    numbers behind it (VOR per player, FAAB efficiency, roster-need fit --
    whatever ``grade_transaction`` actually computed) rather than a vague
    canned phrase, followed by a punchline.

    A+ and F are decisive -- the raw value swing IS the story, so those
    always get the value-driven punchline. The murkier bands (A/B/C/D) key
    the punchline off whichever specific signal is actually why the grade
    landed where it did, when one fired.
    """
    tx = grade.transaction
    adds = " and ".join(m.player.name for m in tx.adds)
    drops = " and ".join(m.player.name for m in tx.drops)
    detail = "; ".join(grade.reasons) if grade.reasons else "no projection data to grade this one"

    if grade.letter == "N/A":
        return detail

    if grade.letter == "A+":
        if adds and drops:
            punch = _p(
                f"{adds} for {drops} is an outright heist.",
                f"{adds} for {drops} is straight-up robbery.",
                vulgar,
            )
        elif adds:
            punch = _p(
                f"{adds} sitting on waivers is a miss by literally everyone else in the league.",
                f"the rest of this league is asleep at the wheel if {adds} was just sitting there.",
                vulgar,
            )
        else:
            punch = _p(
                "cutting dead weight for a clean roster spot -- correct call.",
                "finally took out the trash.",
                vulgar,
            )
        return f"{detail} -- net {grade.score:+.1f} pts. {punch}"

    if grade.letter == "F":
        if adds and drops:
            punch = _p(
                f"gave up {drops} for {adds} -- that's a downgrade, not a move.",
                f"traded {drops} for {adds}? that's not a downgrade, that's self-sabotage.",
                vulgar,
            )
        elif adds:
            punch = _p(
                f"{adds} is a lottery ticket that isn't cashing.",
                f"{adds} is dead weight dressed up as a roster move.",
                vulgar,
            )
        else:
            punch = _p(
                f"cut {drops} for nothing -- gave away real value.",
                f"dropped {drops} for nothing. genuinely brainless.",
                vulgar,
            )
        return f"{detail} -- net {grade.score:+.1f} pts. {punch}"

    punch = None
    for r in grade.reasons:
        if "stole" in r:
            punch = _p(
                "absolute heist -- got away with one there.",
                "robbed the league blind and everyone just let it happen.",
                vulgar,
            )
        elif "overpaid" in r:
            punch = _p(
                "panic bid. the waiver wire could smell the fear.",
                "panic bid. everyone saw you flinch.",
                vulgar,
            )
        elif "below-replacement player" in r:
            punch = _p(
                "real FAAB, spent on nothing. that money's not coming back.",
                "lit actual FAAB on fire for a player who does nothing.",
                vulgar,
            )
        elif "created a hole" in r:
            punch = _p(
                "didn't think that one through -- created a hole for no reason.",
                "didn't think that through at all -- dug your own grave.",
                vulgar,
            )
        elif "already deep" in r:
            punch = _p(
                "as if that position needed another body.",
                "as if that position needed another warm body -- pure hoarding.",
                vulgar,
            )
        elif "fills a starting" in r and "bye week" in r:
            punch = _p(
                "at least the bye-week math checks out.",
                "at least you weren't a complete idiot about the bye week.",
                vulgar,
            )
        elif "reasonable cut" in r:
            punch = _p(
                "correct call -- that roster spot wasn't doing anything.",
                "correct call -- that guy was dead weight anyway.",
                vulgar,
            )
        if punch:
            break

    if punch is None:
        if grade.letter == "A":
            punch = _p("clean, real value -- no notes.", "clean value. no complaints, for once.", vulgar)
        elif grade.letter == "B":
            punch = _p("solid, unspectacular. does the job.", "fine. boring, but fine.", vulgar)
        elif grade.letter == "C":
            punch = _p("a wash. could've stayed home this week.", "a whole lot of nothing. waste of a click.", vulgar)
        else:  # D
            punch = _p(
                "borderline pointless, but at least not actively harmful.",
                "pointless, but at least you didn't actively screw it up.",
                vulgar,
            )

    return f"{detail} -- net {grade.score:+.1f} pts. {punch}"


def _manager_roast(
    recap: WeeklyRecap, review: LineupReview, grade: ManagerGrade, vulgar: bool = False
) -> str:
    """A grade-driven verdict on a manager's week, grounded in the actual
    numbers ``grade_manager_week`` computed (lineup efficiency %, mistake
    count, transaction quality) -- a punchline to follow the specific
    start/sit mistakes already listed, not a restate of them -- with a sting
    added when the grade and the result disagree."""
    detail = "; ".join(grade.reasons) if grade.reasons else ""

    if grade.letter in ("A+", "A"):
        tail = _p(
            "Flawless week." if not review.mistakes else "Nearly flawless -- barely worth mentioning.",
            "Basically perfect." if not review.mistakes else "About as clean as it gets.",
            vulgar,
        )
        if not recap.won:
            tail += _p(
                " Deserved better than the loss.",
                " Got screwed by the matchup, not by yourself.",
                vulgar,
            )
    elif grade.letter == "B":
        tail = _p("Solid week, not spotless.", "Decent. Not winning any awards for it.", vulgar)
    elif grade.letter == "C":
        tail = _p("Left free points on the table.", "Left points on the table like an idiot.", vulgar)
        if recap.won:
            tail += _p(" Won anyway, so no real consequences.", " Won anyway, so who cares.", vulgar)
    elif grade.letter == "D":
        tail = _p("Rough week at the helm.", "Rough week. Genuinely bad process.", vulgar)
        if recap.won:
            tail += _p(" Somehow still won.", " Somehow didn't lose despite yourself.", vulgar)
    else:  # F
        tail = _p(
            "An embarrassing week of lineup management.",
            "A genuinely humiliating week of lineup management.",
            vulgar,
        )
        if recap.won:
            tail += _p(" Won in spite of yourself.", " Won by pure accident.", vulgar)

    return f"{detail}. {tail}" if detail else tail


def _format_transaction_moves(transaction) -> str:
    parts = []
    for m in transaction.moves:
        if m.type == "add":
            tail = f" (${m.bid_amount})" if m.bid_amount else ""
            parts.append(f"+{m.player.name}{tail}")
        else:
            parts.append(f"-{m.player.name}")
    if transaction.kind == "failed_waiver":
        return "whiffed on " + ", ".join(p.lstrip("+") for p in parts)
    return ", ".join(parts)


def format_week_transactions(
    week: int,
    teams: list[TeamTransactions],
    grades: dict[int, TransactionGrade] | None = None,
    vulgar: bool = False,
) -> str:
    """``grades`` (optional) maps ``id(transaction)`` to its ``TransactionGrade``."""
    active = [t for t in teams if t.transactions]
    if not active:
        return f"No transactions in week {week}."
    grades = grades or {}
    lines = [f"Week {week} transactions ({len(active)} teams active):"]
    for t in active:
        lines.append(f"  {t.team_name}:")
        for tx in t.transactions:
            line = f"    {_format_transaction_moves(tx)}"
            grade = grades.get(id(tx))
            if grade:
                line += f"  [{grade.letter}]"
            lines.append(line)
            if grade:
                lines.append(f"      {_transaction_roast(grade, vulgar)}")
    return "\n".join(lines)


def format_manager_grade(grade: ManagerGrade) -> str:
    lines = [f"{grade.team_name}: {grade.letter}"]
    for r in grade.reasons:
        lines.append(f"  - {r}")
    return "\n".join(lines)


def format_league_lineup_report(
    week: int,
    entries: list[tuple[WeeklyRecap, LineupReview]],
    transactions: list[TeamTransactions] | None = None,
    manager_grades: dict[str, ManagerGrade] | None = None,
    transaction_grades: dict[int, TransactionGrade] | None = None,
    vulgar: bool = False,
) -> str:
    """League-wide optimal-lineup report, worst manager (most points left on
    the bench) first. Flags any loss that would have been a win with the
    optimal lineup set, and lists each team's overall grade, start/sit
    mistakes, and graded free-agent/waiver/trade moves for the week."""
    if not entries:
        return f"No matchups found for week {week}."

    ranked = sorted(entries, key=lambda e: e[1].points_left_on_bench, reverse=True)
    txns_by_team = {t.team_name: t for t in (transactions or [])}
    manager_grades = manager_grades or {}
    transaction_grades = transaction_grades or {}

    lines = [f"Week {week} -- optimal lineup report ({len(ranked)} teams):"]
    worst_recap, worst_review = ranked[0]
    lines.append(
        f"\nDumbest manager of the week: {worst_recap.team_name} left "
        f"{worst_review.points_left_on_bench:.1f} points on the bench "
        f"(actual {worst_review.actual_points:.1f}, optimal {worst_review.optimal_points:.1f})."
    )

    flips = []
    for recap, review in ranked:
        if not recap.won and review.optimal_points > recap.opponent_score:
            flips.append(recap)
    if flips:
        lines.append(
            "\nWould have won with the optimal lineup: "
            + ", ".join(r.team_name for r in flips)
        )

    lines.append("\nAll teams (worst lineup management first):")
    for recap, review in ranked:
        actual_result = "W" if recap.won else "L"
        would_have_won = review.optimal_points > recap.opponent_score
        optimal_result = "W" if would_have_won else "L"
        line = (
            f"  - {recap.team_name}: {actual_result} {recap.score:.1f}-{recap.opponent_score:.1f} "
            f"vs {recap.opponent_name}  |  optimal {review.optimal_points:.1f} ({optimal_result})  "
            f"|  left {review.points_left_on_bench:.1f} pts on bench"
        )
        grade = manager_grades.get(recap.team_name)
        if grade:
            line += f"  |  grade: {grade.letter}"
        if would_have_won and not recap.won:
            line += "  <-- WOULD HAVE WON"
        lines.append(line)

        for m in review.mistakes[:2]:
            lines.append(
                f"      * started {m.started.name} ({m.started_points:.1f}) over "
                f"{m.benched.name} ({m.benched_points:.1f}) on the bench "
                f"[-{m.points_lost:.1f} pts]"
            )
        if grade:
            lines.append(f"      {_manager_roast(recap, review, grade, vulgar)}")

        txns = txns_by_team.get(recap.team_name)
        if txns and txns.transactions:
            for tx in txns.transactions:
                tx_grade = transaction_grades.get(id(tx))
                suffix = f"  [{tx_grade.letter}]" if tx_grade else ""
                lines.append(f"      move: {_format_transaction_moves(tx)}{suffix}")
                if tx_grade:
                    lines.append(f"        {_transaction_roast(tx_grade, vulgar)}")

    return "\n".join(lines)


def format_tiers(players: list[Player], limit_per_tier: int = 8) -> str:
    grouped = tiers(players)
    if not grouped:
        return "No projection data available to build tiers."
    lines = []
    for i, tier in enumerate(grouped[:10], 1):
        lines.append(f"Tier {i}:")
        for p in tier[:limit_per_tier]:
            lines.append("  - " + format_player(p))
    return "\n".join(lines)
