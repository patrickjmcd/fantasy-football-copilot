"""Tests for the playoff odds simulation."""

from __future__ import annotations

import json

import pytest

from fantasy_core.playoffs import odds_tier, playoff_odds
from fantasy_core.playoffs_cli import main as cli_main


def league(remaining=True):
    # Four teams, two spots, one bye; A is dominant, D is hopeless.
    teams = [
        {"name": "A", "scores": [150, 148, 152, 149], "wins": 4, "losses": 0},
        {"name": "B", "scores": [120, 118, 125, 121], "wins": 2, "losses": 2},
        {"name": "C", "scores": [119, 121, 117, 122], "wins": 2, "losses": 2},
        {"name": "D", "scores": [90, 92, 88, 91], "wins": 0, "losses": 4},
    ]
    sched = [{"week": 5, "home": "A", "away": "D"}, {"week": 5, "home": "B", "away": "C"}]
    return {"playoff_teams": 2, "byes": 1, "reg_season_weeks": 5, "teams": teams,
            "remaining": sched if remaining else []}


def test_odds_and_status():
    odds = {t.name: t for t in playoff_odds(league(), sims=4000, seed=7)}
    assert odds["A"].status == "clinched" and odds["A"].playoff_pct == 1.0
    assert odds["D"].status == "eliminated" and odds["D"].playoff_pct == 0.0
    assert odds["A"].bye_pct > 0.99
    # B and C split the last spot roughly evenly.
    assert 0.3 < odds["B"].playoff_pct < 0.7
    assert odds["B"].playoff_pct + odds["C"].playoff_pct == pytest.approx(1.0)
    assert odds["A"].all_play == "12-0" and odds["D"].all_play == "0-12"
    assert odds["A"].remaining_opp_mean == pytest.approx(odds["D"].projected_mean)
    assert odds_tier(odds["A"]) == "CLINCHED" and odds_tier(odds["D"]) == "ELIMINATED"
    assert sum(odds["B"].seed_pct) == pytest.approx(1.0)


def test_season_over_is_deterministic():
    odds = playoff_odds(league(remaining=False), sims=50, seed=1)
    # Season over: B wins the tiebreak with C on points for (484 vs 479).
    assert [t.name for t in odds if t.playoff_pct == 1.0] == ["A", "B"]


def test_unknown_team_in_schedule():
    data = league()
    data["remaining"].append({"week": 5, "home": "A", "away": "Z"})
    with pytest.raises(ValueError):
        playoff_odds(data, sims=10)


def test_cli_json(tmp_path, capsys):
    f = tmp_path / "l.json"
    f.write_text(json.dumps(league()))
    assert cli_main([str(f), "--sims", "500", "--seed", "3", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["playoff_teams"] == 2 and out["teams"][0]["name"] == "A"
    assert cli_main([str(f), "--sims", "500"]) == 0
    assert "2 playoff spots" in capsys.readouterr().out


def test_standings_only_input():
    data = league()
    pa = {"A": 400, "B": 470, "C": 480, "D": 600}
    for t in data["teams"]:
        t["points_for"] = sum(t.pop("scores"))
        t["points_against"] = pa[t["name"]]
    odds = {t.name: t for t in playoff_odds(data, sims=2000, seed=2)}
    assert odds["A"].status == "clinched" and not odds["A"].has_weekly
    assert odds["A"].all_play == "-"
    assert 0.2 < odds["B"].playoff_pct < 0.8
    del data["teams"][0]["points_against"]
    with pytest.raises(ValueError):
        playoff_odds(data, sims=10)


def test_swing():
    from fantasy_core.playoffs import swing
    sw = swing(league(), 5, "B", "C", sims=500, seed=4)
    # Last week, winner-take-the-spot: the winner is in, the loser is out.
    assert sw["B"]["B"] == 1.0 and sw["B"]["C"] == 0.0
    assert sw["C"]["C"] == 1.0 and sw["C"]["B"] == 0.0
    with pytest.raises(ValueError):
        swing(league(), 5, "A", "B", sims=10)


def test_points_spot():
    from fantasy_core.playoffs import seed_order
    wins = {"A": 9, "B": 8, "C": 6, "D": 6, "E": 3}
    pf = {"A": 1400, "B": 1300, "C": 1200, "D": 1250, "E": 1500}
    # Top 2 by record, then the best points for of the rest (E, at 3 wins).
    assert seed_order(wins, pf, 3, 1) == ["A", "B", "E", "D", "C"]
    assert seed_order(wins, pf, 3, 0)[:3] == ["A", "B", "D"]

    data = league(remaining=False)
    # Season over: A gets the record spot, then B has the most points left.
    data["playoff_teams"], data["points_spots"] = 2, 1
    odds = {t.name: t for t in playoff_odds(data, sims=50, seed=1)}
    assert odds["A"].playoff_pct == 1.0
    assert odds["B"].playoff_pct == 1.0 and odds["B"].points_spot_pct == 1.0
    # With a points spot, D can't be called eliminated while games remain.
    live = league()
    live["points_spots"] = 1
    assert {t.name: t for t in playoff_odds(live, sims=200, seed=1)}["D"].status == ""
    with pytest.raises(ValueError):
        playoff_odds(dict(live, points_spots=2), sims=10)  # byes=1 + 2 > 2 spots


def test_head_to_head_tiebreaker():
    from fantasy_core.playoffs import seed_order
    wins = {"A": 7, "B": 7, "C": 5}
    pf = {"A": 1500, "B": 1400, "C": 1600}
    assert seed_order(wins, pf, 2) == ["A", "B", "C"]
    assert seed_order(wins, pf, 2, h2h={("B", "A"): 2}) == ["B", "A", "C"]
    # Three-way tie: head-to-head pct among the tied teams, then PF.
    wins = {"A": 6, "B": 6, "C": 6}
    h2h = {("C", "A"): 1, ("C", "B"): 1, ("A", "B"): 1}
    assert seed_order(wins, {"A": 1, "B": 3, "C": 2}, 2, h2h=h2h) == ["C", "A", "B"]


def test_head_to_head_needs_opponents_and_runs():
    import pytest
    from fantasy_core.playoffs import playoff_odds
    base = {"playoff_teams": 1, "tiebreaker": "head_to_head", "remaining": [], "teams": [
        {"name": "A", "scores": [100, 90], "opponents": ["B", "B"], "wins": 1, "losses": 1},
        {"name": "B", "scores": [90, 120], "opponents": ["A", "A"], "wins": 1, "losses": 1},
    ]}
    # Split series 1-1: falls to points for (B 210 > A 190).
    assert playoff_odds(base, sims=50, seed=1)[0].name == "B"
    bad = {**base, "teams": [{k: v for k, v in t.items() if k != "opponents"} for t in base["teams"]]}
    with pytest.raises(ValueError):
        playoff_odds(bad, sims=10)
