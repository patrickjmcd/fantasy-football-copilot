"""Tests for the platform-agnostic draft brain.

These run without any Yahoo/ESPN credentials — they exercise the shared logic
that both MCP servers depend on.
"""

from fantasy_core import (
    DraftPick,
    DraftState,
    Player,
    Position,
    RosterMove,
    RosterSettings,
    Transaction,
    WeeklyPlayerResult,
    drop_candidates,
    grade_manager_week,
    grade_transaction,
    recommend,
    recommend_waivers,
    review_lineup,
    roster_needs,
    tiers,
)


def mk(
    name,
    pos,
    proj=None,
    adp=None,
    rank=None,
    percent_rostered=None,
    percent_started=None,
    injury_status="",
):
    return Player(
        id=name,
        name=name,
        position=Position.normalize(pos),
        projected_points=proj,
        adp=adp,
        overall_rank=rank,
        percent_rostered=percent_rostered,
        percent_started=percent_started,
        injury_status=injury_status,
    )


def projected_pool():
    # A believable pool with projections at each position.
    players = []
    for i in range(1, 13):
        players.append(mk(f"RB{i}", "RB", proj=260 - i * 12, adp=i * 2))
    for i in range(1, 13):
        players.append(mk(f"WR{i}", "WR", proj=250 - i * 10, adp=i * 2 + 1))
    for i in range(1, 6):
        players.append(mk(f"QB{i}", "QB", proj=340 - i * 8, adp=i * 20))
    for i in range(1, 5):
        players.append(mk(f"TE{i}", "TE", proj=180 - i * 20, adp=i * 25))
    return players


def test_position_normalization():
    assert Position.normalize("D/ST") is Position.DST
    assert Position.normalize("def") is Position.DST
    assert Position.normalize("pk") is Position.K
    assert Position.normalize("wr") is Position.WR
    assert Position.normalize("garbage") is None


def test_roster_needs_start_empty():
    settings = RosterSettings.standard()
    needs = {n.position: n for n in roster_needs([], settings)}
    assert needs[Position.RB].remaining == 2
    assert needs[Position.QB].remaining == 1


def test_roster_needs_fill():
    settings = RosterSettings.standard()
    roster = [mk("A", "RB"), mk("B", "RB")]
    needs = {n.position: n for n in roster_needs(roster, settings)}
    assert needs[Position.RB].remaining == 0
    assert needs[Position.WR].remaining == 2


def test_recommend_with_projections_prefers_value():
    state = DraftState(
        settings=RosterSettings.standard(),
        available=projected_pool(),
        num_teams=10,
        my_team_id="1",
    )
    recs = recommend(state, strategy="balanced", limit=5)
    assert recs, "should produce recommendations"
    # The top rec should carry a value-over-replacement reason.
    assert any("replacement" in r.lower() for r in recs[0].reasons)
    # Scores should be sorted descending.
    scores = [r.score for r in recs]
    assert scores == sorted(scores, reverse=True)


def test_recommend_need_strategy_shifts_toward_holes():
    pool = projected_pool()
    # Already have two elite RBs; a "need" strategy should stop piling on RB.
    roster_picks = [
        DraftPick(1, 1, "1", mk("RB1", "RB", proj=248)),
        DraftPick(2, 1, "1", mk("RB2", "RB", proj=236)),
    ]
    state = DraftState(
        settings=RosterSettings.standard(),
        picks=roster_picks,
        available=[p for p in pool if p.name not in {"RB1", "RB2"}],
        num_teams=10,
        my_team_id="1",
    )
    need_recs = recommend(state, strategy="need", limit=3)
    top_positions = {r.player.position for r in need_recs}
    # With RB starters filled, the need strategy should surface non-RB starters.
    assert top_positions != {Position.RB}


def test_recommend_without_projections_uses_rank():
    # Yahoo-style pool: no projections, only ranks/ADP.
    pool = [mk(f"P{i}", "RB" if i % 2 else "WR", rank=i, adp=i) for i in range(1, 30)]
    state = DraftState(
        settings=RosterSettings.standard(),
        available=pool,
        num_teams=10,
        my_team_id="1",
    )
    recs = recommend(state, strategy="balanced", limit=5)
    assert recs
    # Best rank should come out on or near top and cite its rank.
    assert any("rank" in r.lower() for r in recs[0].reasons)


def test_tiers_with_projections_breaks_on_gaps():
    players = [
        mk("A", "RB", proj=300),
        mk("B", "RB", proj=298),
        mk("C", "RB", proj=260),  # big gap -> new tier
        mk("D", "RB", proj=258),
    ]
    grouped = tiers(players, drop_threshold=12)
    assert len(grouped) == 2
    assert [p.name for p in grouped[0]] == ["A", "B"]


def test_tiers_without_projections_falls_back_to_rank():
    players = [mk(f"P{i}", "WR", rank=i) for i in [1, 2, 3, 20, 21]]
    grouped = tiers(players)
    assert len(grouped) == 2
    assert {p.name for p in grouped[0]} == {"P1", "P2", "P3"}


def test_recommend_waivers_prioritizes_need():
    settings = RosterSettings.standard()
    roster = [mk("WR1", "WR", proj=150), mk("WR2", "WR", proj=140)]
    free_agents = [
        mk("RB_FA", "RB", proj=100, percent_rostered=40),
        mk("WR_FA", "WR", proj=100, percent_rostered=40),
    ]
    targets = recommend_waivers(roster, free_agents, settings, num_teams=10, strategy="need")
    assert targets[0].player.name == "RB_FA"
    assert any("need" in r for r in targets[0].reasons)


def test_recommend_waivers_trend_bonus_breaks_tie():
    settings = RosterSettings.standard()
    roster = [mk("WR1", "WR", rank=50), mk("WR2", "WR", rank=55)]
    trending = mk("Hot_FA", "WR", rank=120, percent_rostered=20, percent_started=45)
    static = mk("Cold_FA", "WR", rank=120, percent_rostered=20, percent_started=20)
    targets = recommend_waivers(
        roster, [trending, static], settings, num_teams=10, strategy="balanced"
    )
    order = [t.player.name for t in targets]
    assert order.index("Hot_FA") < order.index("Cold_FA")
    hot = next(t for t in targets if t.player.name == "Hot_FA")
    assert any("trending up" in r for r in hot.reasons)


def test_recommend_waivers_yahoo_style_fallback():
    # No projections and no percent_started (Yahoo shape) shouldn't crash and
    # should still order sensibly by rank.
    settings = RosterSettings.standard()
    roster = [mk("QB1", "QB", rank=10)]
    free_agents = [mk(f"P{i}", "RB", rank=i) for i in range(50, 60)]
    targets = recommend_waivers(roster, free_agents, settings, num_teams=10, strategy="balanced")
    assert targets
    assert targets[0].player.name == "P50"


def test_recommend_waivers_suggests_faab_only_when_budget_given():
    settings = RosterSettings.standard()
    roster = [mk("WR1", "WR", proj=150)]
    free_agents = [mk("RB_FA", "RB", proj=100)]
    no_budget = recommend_waivers(roster, free_agents, settings, num_teams=10)
    assert no_budget[0].suggested_faab is None
    with_budget = recommend_waivers(roster, free_agents, settings, num_teams=10, faab_budget=100)
    assert with_budget[0].suggested_faab is not None
    assert 0 <= with_budget[0].suggested_faab <= 100


def test_recommend_waivers_need_strategy_penalizes_saturated_position_more():
    # Regression: a flat -20 penalty for an already-full position was swamped
    # by a backup QB's raw VOR (100+ pts in real ESPN data), so "need" barely
    # differed from "balanced" and kept recommending QB adds nobody could
    # start. The penalty should scale with the candidate's own value instead.
    settings = RosterSettings.standard()
    roster = [mk("QB1", "QB", rank=5), mk("QB2", "QB", rank=20)]  # saturated in a 1-QB league
    free_agents = [mk("QB_FA", "QB", rank=60, percent_rostered=30)]

    need_targets = recommend_waivers(roster, free_agents, settings, num_teams=10, strategy="need")
    bpa_targets = recommend_waivers(roster, free_agents, settings, num_teams=10, strategy="bpa")

    assert need_targets[0].score < bpa_targets[0].score


def test_drop_candidates_surfaces_injury_first():
    settings = RosterSettings.standard()
    roster = [
        mk("Healthy_Low", "WR", proj=20),
        mk("Injured_Mid", "WR", proj=40, injury_status="IR"),
        mk("Star", "WR", proj=200),
    ]
    candidates = drop_candidates(roster, settings, num_teams=10, limit=5)
    assert candidates[0].player.name == "Injured_Mid"
    assert any("injury" in r for r in candidates[0].reasons)


def test_drop_candidates_empty_roster():
    assert drop_candidates([], RosterSettings.standard()) == []


def test_drop_candidates_wider_pool_gives_meaningful_vor():
    # Regression: with only the roster as the replacement-level pool, the
    # baseline collapses to roughly your own worst player at each position,
    # so every VOR reads ~0 regardless of actual talent gap.
    settings = RosterSettings.standard()
    roster = [mk("Bench_RB", "RB", proj=90), mk("Star_RB", "RB", proj=250)]
    deep_pool = roster + [mk(f"FA_RB{i}", "RB", proj=80 - i) for i in range(1, 10)]

    narrow = drop_candidates(roster, settings, num_teams=10)
    wide = drop_candidates(roster, settings, num_teams=10, league_pool=deep_pool)

    narrow_reasons = next(c for c in narrow if c.player.name == "Bench_RB").reasons
    wide_reasons = next(c for c in wide if c.player.name == "Bench_RB").reasons
    assert any("+0 pts" in r for r in narrow_reasons)
    assert any("+19 pts" in r for r in wide_reasons)


def test_snake_picks_until_my_turn():
    # 10-team snake, I'm slot 3. After 2 picks made, I'm on the clock next.
    state = DraftState(
        settings=RosterSettings.standard(),
        picks=[
            DraftPick(1, 1, "1", mk("x", "RB")),
            DraftPick(2, 1, "2", mk("y", "RB")),
        ],
        num_teams=10,
        my_draft_slot=3,
    )
    assert state.next_overall_pick == 3
    assert state.picks_until_my_turn() == 0

    # Slot 1 in round 1: after pick 3 done, the snake turns at picks 20/21.
    state2 = DraftState(
        settings=RosterSettings.standard(),
        picks=[DraftPick(i, 1, str(i), mk(f"p{i}", "RB")) for i in range(1, 4)],
        num_teams=10,
        my_draft_slot=1,
    )
    # next pick is 4; slot 1 picks again at overall 20 (end of round 2 snake).
    assert state2.picks_until_my_turn() == 16


def wk(name, pos, slot, points, proj=0.0):
    return WeeklyPlayerResult(
        player=mk(name, pos),
        slot=slot,
        points=points,
        projected_points=proj,
    )


def test_review_lineup_finds_points_left_on_bench():
    settings = RosterSettings(
        slots={
            Position.QB: 1,
            Position.RB: 2,
            Position.WR: 2,
            Position.TE: 1,
            Position.K: 1,
            Position.DST: 1,
        },
        flex=1,
        superflex=0,
        bench=3,
    )
    results = [
        wk("QB1", "QB", "QB", 20),
        wk("RB1", "RB", "RB", 15),
        wk("RB2", "RB", "RB", 10),
        wk("WR1", "WR", "WR", 12),
        wk("WR2", "WR", "WR", 8),
        wk("TE1", "TE", "TE", 6),
        wk("K1", "K", "K", 7),
        wk("DST1", "DST", "D/ST", 9),
        wk("Flex_WR", "WR", "FLEX", 5),  # started in flex, but weak
        wk("Bench_RB", "RB", "BE", 18),  # should have started in flex instead
        wk("Bench_WR", "WR", "BE", 3),
    ]
    review = review_lineup(results, settings)
    assert review.actual_points == 92
    # optimal swaps Bench_RB (18) into flex in place of Flex_WR (5)
    assert review.optimal_points == 105
    assert review.points_left_on_bench == 13.0
    assert len(review.mistakes) == 1
    mistake = review.mistakes[0]
    assert mistake.benched.name == "Bench_RB"
    assert mistake.started.name == "Flex_WR"
    assert mistake.points_lost == 13.0


def test_grade_transaction_upgrade_swap_grades_well():
    levels = {Position.RB: 100.0, Position.WR: 100.0, Position.TE: 60.0}
    tx = Transaction(
        team_name="T1",
        kind="waiver",
        moves=[
            RosterMove("add", mk("Good_TE", "TE", proj=90)),  # +30 VOR
            RosterMove("drop", mk("Bad_WR", "WR", proj=70)),  # -30 VOR
        ],
    )
    grade = grade_transaction(tx, levels)
    assert grade.score == 60.0  # +30 gained, -(-30) for dropping a below-replacement player
    assert grade.letter == "A+"


def test_grade_transaction_speculative_add_grades_poorly():
    levels = {Position.WR: 150.0}
    tx = Transaction(
        team_name="T1",
        kind="waiver",
        moves=[RosterMove("add", mk("Deep_Bench_WR", "WR", proj=20))],  # -130 VOR
    )
    grade = grade_transaction(tx, levels)
    assert grade.score == -130.0
    assert grade.letter == "F"


def test_grade_transaction_dropping_a_bad_player_is_addition_by_subtraction():
    levels = {Position.WR: 100.0}
    tx = Transaction(
        team_name="T1",
        kind="waiver",
        moves=[RosterMove("drop", mk("Bad_WR", "WR", proj=60))],  # -40 VOR dropped
    )
    grade = grade_transaction(tx, levels)
    assert grade.score == 40.0
    assert grade.letter == "A+"


def test_grade_transaction_failed_waiver_is_ungraded():
    levels = {Position.RB: 100.0}
    tx = Transaction(
        team_name="T1",
        kind="failed_waiver",
        moves=[RosterMove("add", mk("Target_RB", "RB", proj=150))],
    )
    grade = grade_transaction(tx, levels)
    assert grade.letter == "N/A"
    assert grade.score == 0.0


def test_grade_transaction_dampens_streaming_positions():
    # Same VOR gap (+40), but at DST it should count for far less than at RB
    # since DST is a legitimate weekly stream, not a real roster investment.
    levels = {Position.RB: 100.0, Position.DST: 60.0}
    rb_swap = Transaction(
        "T1", "waiver",
        [RosterMove("add", mk("Good_RB", "RB", proj=140)), RosterMove("drop", mk("Bad_RB", "RB", proj=100))],
    )
    dst_swap = Transaction(
        "T1", "waiver",
        [RosterMove("add", mk("Good_DST", "DST", proj=100)), RosterMove("drop", mk("Bad_DST", "DST", proj=60))],
    )
    rb_grade = grade_transaction(rb_swap, levels)
    dst_grade = grade_transaction(dst_swap, levels)
    assert rb_grade.score == 40.0
    assert dst_grade.score == 8.0  # 40 * 0.2 dampening
    assert rb_grade.letter == "A+"
    assert dst_grade.letter == "A"


def test_grade_transaction_faab_steal_is_rewarded():
    levels = {Position.WR: 100.0}
    tx = Transaction(
        "T1", "waiver",
        [RosterMove("add", mk("Good_WR", "WR", proj=140), bid_amount=1)],  # +40 VOR, fair ~$30, paid $1
    )
    grade = grade_transaction(tx, levels)
    assert grade.score == 42.0  # 40 VOR + 2 steal bonus
    assert any("stole" in r for r in grade.reasons)


def test_grade_transaction_faab_overpay_is_penalized():
    levels = {Position.WR: 100.0}
    tx = Transaction(
        "T1", "waiver",
        [RosterMove("add", mk("Good_WR", "WR", proj=110), bid_amount=50)],  # +10 VOR, fair ~$8, paid $50
    )
    grade = grade_transaction(tx, levels)
    assert grade.score == 7.0  # 10 VOR - 3 overpay penalty
    assert any("overpaid" in r for r in grade.reasons)


def test_grade_transaction_wasted_faab_on_bad_player_is_penalized():
    levels = {Position.WR: 100.0}
    tx = Transaction(
        "T1", "waiver",
        [RosterMove("add", mk("Bad_WR", "WR", proj=50), bid_amount=10)],  # -50 VOR, still cost $10
    )
    grade = grade_transaction(tx, levels)
    assert grade.score == -54.0  # -50 VOR - 4 wasted-bid penalty
    assert any("below-replacement" in r for r in grade.reasons)


def test_grade_transaction_zero_bid_add_gets_no_faab_adjustment():
    levels = {Position.WR: 100.0}
    tx = Transaction(
        "T1", "waiver",
        [RosterMove("add", mk("Good_WR", "WR", proj=140), bid_amount=None)],
    )
    grade = grade_transaction(tx, levels)
    assert grade.score == 40.0  # no FAAB nudge when there was no competitive bid


def _wr_settings(bench=2):
    return RosterSettings(slots={Position.WR: 1}, flex=0, superflex=0, bench=bench)


def test_grade_transaction_need_adjustment_rewards_filling_a_hole():
    settings = _wr_settings()
    levels = {Position.WR: 100.0}
    roster = [mk("New_WR", "WR", proj=95), mk("Existing_RB", "RB", proj=100)]  # no other WR
    tx = Transaction("T1", "waiver", [RosterMove("add", mk("New_WR", "WR", proj=95))])  # -5 VOR
    plain = grade_transaction(tx, levels)
    needs_aware = grade_transaction(tx, levels, roster, settings)
    assert plain.score == -5.0
    assert needs_aware.score == -1.0  # -5 VOR + 4.0 need-fill bonus
    assert any("fills a starting WR need" in r for r in needs_aware.reasons)


def test_grade_transaction_need_adjustment_penalizes_piling_on():
    settings = _wr_settings(bench=3)
    levels = {Position.WR: 100.0}
    roster = [mk(f"WR{i}", "WR", proj=110) for i in range(3)] + [mk("New_WR", "WR", proj=140)]
    tx = Transaction("T1", "waiver", [RosterMove("add", mk("New_WR", "WR", proj=140))])  # +40 VOR
    plain = grade_transaction(tx, levels)
    needs_aware = grade_transaction(tx, levels, roster, settings)
    assert plain.score == 40.0
    assert needs_aware.score == 37.0  # +40 VOR - 3.0 already-deep penalty
    assert any("already deep at WR" in r for r in needs_aware.reasons)


def test_grade_transaction_need_adjustment_penalizes_creating_a_hole():
    settings = _wr_settings()
    levels = {Position.WR: 100.0}
    roster = []  # dropped their only WR -- current roster already reflects the drop
    tx = Transaction("T1", "waiver", [RosterMove("drop", mk("Only_WR", "WR", proj=110))])
    plain = grade_transaction(tx, levels)
    needs_aware = grade_transaction(tx, levels, roster, settings)
    assert plain.score == -10.0  # -dropped_vor = -(110-100)
    assert needs_aware.score == -14.0  # -10 - 4.0 creates-a-hole penalty
    assert any("created a hole at WR" in r for r in needs_aware.reasons)


def test_grade_transaction_need_adjustment_rewards_cutting_surplus():
    settings = _wr_settings(bench=3)
    levels = {Position.WR: 100.0}
    roster = [mk(f"WR{i}", "WR", proj=90) for i in range(2)]  # 2 left, only need 1 -- still surplus
    tx = Transaction("T1", "waiver", [RosterMove("drop", mk("WR_cut", "WR", proj=90))])  # -10 VOR -> +10 score
    plain = grade_transaction(tx, levels)
    needs_aware = grade_transaction(tx, levels, roster, settings)
    assert plain.score == 10.0
    assert needs_aware.score == 11.0  # +10 + 1.0 surplus-cut bonus
    assert any("reasonable cut" in r for r in needs_aware.reasons)


def test_grade_transaction_bye_week_creates_a_real_need():
    settings = _wr_settings()
    levels = {Position.WR: 100.0}
    only_wr = mk("Only_WR", "WR", proj=110)
    only_wr.bye_week = 5
    roster = [only_wr]  # on paper, roster requirement is met
    tx = Transaction("T1", "waiver", [RosterMove("add", mk("Bye_Fill", "WR", proj=95))])  # -5 VOR
    without_week = grade_transaction(tx, levels, roster, settings)  # no week -> bye is invisible
    with_week = grade_transaction(tx, levels, roster, settings, week=5)
    assert without_week.score == -5.0  # roster looks full, no need bonus
    assert with_week.score == -1.0  # bye-aware: the only WR can't play week 5 -- real need
    assert any("bye week" in r for r in with_week.reasons)


def test_grade_transaction_bye_week_does_not_matter_in_other_weeks():
    settings = _wr_settings()
    levels = {Position.WR: 100.0}
    only_wr = mk("Only_WR", "WR", proj=110)
    only_wr.bye_week = 5
    roster = [only_wr]
    tx = Transaction("T1", "waiver", [RosterMove("add", mk("Bye_Fill", "WR", proj=95))])
    with_other_week = grade_transaction(tx, levels, roster, settings, week=6)
    assert with_other_week.score == -5.0  # no bye this week -- roster is genuinely full


def test_grade_manager_week_perfect_lineup_no_transactions_is_top_grade():
    settings = RosterSettings(slots={Position.QB: 1}, flex=0, superflex=0, bench=0)
    results = [wk("QB1", "QB", "QB", 20)]
    review = review_lineup(results, settings)
    grade = grade_manager_week("Team A", review, [])
    assert grade.letter == "A+"


def test_grade_manager_week_bad_transactions_pull_the_grade_down():
    settings = RosterSettings(
        slots={Position.QB: 1, Position.RB: 1, Position.WR: 1}, flex=1, superflex=0, bench=1
    )
    results = [
        wk("QB1", "QB", "QB", 20),
        wk("RB1", "RB", "RB", 10),
        wk("WR1", "WR", "WR", 10),
        wk("Flex_WR", "WR", "FLEX", 5),
        wk("Bench_RB", "RB", "BE", 4),  # not better than what's started -- lineup is optimal
    ]
    review = review_lineup(results, settings)
    assert review.points_left_on_bench == 0.0

    levels = {Position.WR: 150.0}
    bad_tx = Transaction(
        team_name="Team A",
        kind="waiver",
        moves=[RosterMove("add", mk("Deep_Bench_WR", "WR", proj=20))],
    )
    grade = grade_manager_week("Team A", review, [grade_transaction(bad_tx, levels)])
    assert grade.letter != "A+"
    assert grade.score < 100.0


def test_review_lineup_no_mistakes_when_already_optimal():
    settings = RosterSettings(
        slots={Position.QB: 1, Position.RB: 1},
        flex=0,
        superflex=0,
        bench=1,
    )
    results = [
        wk("QB1", "QB", "QB", 20),
        wk("RB1", "RB", "RB", 15),
        wk("Bench_RB", "RB", "BE", 5),
    ]
    review = review_lineup(results, settings)
    assert review.points_left_on_bench == 0.0
    assert review.mistakes == []
