from fantasy_web.bubble import render


def _cfg():
    teams = [
        {"name": "A", "scores": [130, 120], "opponents": ["B", "C"], "wins": 2, "losses": 0, "points_against": 200},
        {"name": "B", "scores": [100, 125], "opponents": ["A", "D"], "wins": 1, "losses": 1, "points_against": 240},
        {"name": "C", "scores": [110, 90], "opponents": ["D", "A"], "wins": 1, "losses": 1, "points_against": 225},
        {"name": "D <&>", "scores": [115, 95], "opponents": ["C", "B"], "wins": 0, "losses": 2, "points_against": 235},
    ]
    for t in teams:  # opponents refer to names; keep D's real name in sync
        t["opponents"] = ["D <&>" if o == "D" else o for o in t["opponents"]]
    data = {"playoff_teams": 2, "byes": 0, "tiebreaker": "head_to_head", "teams": teams,
            "remaining": [{"week": 3, "home": "A", "away": "D <&>"}, {"week": 3, "home": "B", "away": "C"}]}
    return dict(slug="lg", league_name="Test League", accent="#19b5a5", data=data, after="After Week 2 of 3",
                kicker="k", meta=["2 spots"], lower_tab="t", lower_h2="h", lower_p="p", ticker=[("x", "y")],
                rules_caption="c", notes="n", footer="f", games=[(3, "B", "C", "g")],
                cases={t["name"]: "case" for t in teams})


def test_render_bubble_page():
    out = render(_cfg())
    assert out.startswith("<!doctype html>") and out.rstrip().endswith("</html>")
    assert '<meta name="ff:league" content="Test League">' in out and "--accent:#19b5a5" in out
    assert ".bc-table" in out  # ff.css inlined
    assert "D &lt;&amp;&gt;" in out and "D <&>" not in out.split("</head>")[1]
    assert out.count('class="bc-card"') == 4 and "Playoff line" in out
