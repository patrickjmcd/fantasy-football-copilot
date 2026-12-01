"""Playoff odds from the command line.

    ff-playoff-odds --espn                    # pull the ESPN league live
    ff-playoff-odds --espn --dump espn.json   # ...and save the input
    ff-playoff-odds league.json               # any league, from a JSON file
    ff-playoff-odds league.json --json        # machine-readable output

The JSON input shape is documented in fantasy_core/playoffs.py. Yahoo
leagues are built by hand (or by the fantasy-playoffs skill) from the
standings, scoreboard and schedule pages.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys

from .playoffs import format_playoff_table, odds_tier, playoff_odds


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", nargs="?", help="league JSON (omit with --espn)")
    ap.add_argument("--espn", action="store_true", help="pull the ESPN league from its API")
    ap.add_argument("--dump", help="write the input JSON here")
    ap.add_argument("--points-spots", type=int, help="playoff spots that go to the highest points for "
                    "among teams that missed on record (overrides the input)")
    ap.add_argument("--sims", type=int, default=20000)
    ap.add_argument("--seed", type=int, help="random seed, for repeatable numbers")
    ap.add_argument("--json", action="store_true", help="print results as JSON")
    args = ap.parse_args(argv)

    if args.espn:
        from mcp_espn.client import get_playoff_inputs
        data = get_playoff_inputs()
    elif args.file:
        with open(args.file) as f:
            data = json.load(f)
    else:
        ap.error("give a league JSON file or --espn")
    if args.points_spots is not None:
        data["points_spots"] = args.points_spots
    if args.dump:
        with open(args.dump, "w") as f:
            json.dump(data, f, indent=2)

    odds = playoff_odds(data, sims=args.sims, seed=args.seed)
    if args.json:
        out = []
        for t in odds:
            d = dataclasses.asdict(t)
            d.update(record=t.record, all_play=t.all_play, luck=round(t.luck, 2), tier=odds_tier(t))
            out.append(d)
        json.dump({"playoff_teams": data["playoff_teams"], "byes": data.get("byes", 0),
                   "points_spots": data.get("points_spots", 0), "teams": out},
                  sys.stdout, indent=2)
        print()
    else:
        print(format_playoff_table(odds, data["playoff_teams"], data.get("byes", 0),
                                   data.get("points_spots", 0)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
