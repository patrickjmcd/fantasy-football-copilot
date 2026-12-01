---
name: fantasy-playoffs
description: >
  Generate "The Bubble Watch" playoff picture page for the user's fantasy
  football leagues (one ESPN via the API, two Yahoo via claude-in-chrome):
  every team's season so far and its chances of making the playoffs, from a
  simulation of the rest of the regular season. Use when the user asks for
  a playoff picture, playoff odds, "who's going to make it", bubble watch,
  or clinching/elimination scenarios for any or all of their leagues.
---

# Fantasy Football Playoff Picture ("The Bubble Watch")

Looks at the whole season so far and forward to the end of the regular
season: how good each team actually is, how lucky it's been, how hard its
remaining schedule is, and how likely it is to make the playoffs. A
companion to `fantasy-preview` (The Morning Line) and `fantasy-recap`
(Roster Malpractice), with the same leagues, tone rules and look. Most useful
from about week 8 to the last regular-season week.

**Audience is the league, not the user.** As with the other two reports,
the page is shared with every manager: cover every team in the league, in
third person (no "you"/"your"). Don't visually highlight the user's own team
(the registry's "My Team Name" column): no bold or accented row, no
`class="me"`, no "(you)" marker, no pinning it to the top. Its card gets the
same depth and the same bite as everyone else's.

## League registry and tone

Same three leagues as the other reports (`fh-fall-08`,
`bwdg-boolean-brigade`, `mcdonagh-football-league`). Real IDs, team IDs,
display names and tone live in `.claude/skills/fantasy-leagues.local.md`
(gitignored, never committed). **Check each league's tone before writing a
word**: `reserved` (wit and light snark, no profanity, nothing personal) or
`uncensored` (full roast voice, profanity fine when the numbers earn it).
The tone steers the writing only: never print it on the page (no
"Uncensored" or "Reserved" in the masthead or anywhere else).

## The numbers: `ff-playoff-odds`

`fantasy_core/playoffs.py` does the maths, so every league is scored the
same way:

- **Season form**: record, points for, average score, last-3-week average,
  and the **all-play record** (each week, a win over every team that scored
  less): the truest measure of how good a team is, independent of who it
  happened to play.
- **Luck**: actual wins minus Pythagorean expected wins (exponent 2, as in
  the recap's Power Rankings).
- **SOS**: the average projected score of each team's remaining opponents.
- **Odds**: 20,000 simulated finishes. Each remaining game draws both
  scores from a normal distribution around the team's projected average
  (season average with recent form weighted 25%, pulled slightly toward the
  league average) and its own week-to-week spread. Seeds go by record, then
  points for (both platforms' default tiebreaker; check the league's
  settings if a league uses something else and say so on the page).
  Output per team: playoff %, bye %, average seed, projected final wins.
- **Points-for spots**: some leagues give the last spot(s) to the highest
  points for among teams that missed on record (input `points_spots`;
  for ESPN, `ESPN_PLAYOFF_POINTS_SPOTS` in `.env`, or `--points-spots`).
  The registry's Teams / Notes column says which leagues do; check it every
  time, because it changes the whole race. Each team also gets a "via PF" %
  (how often it got in through that spot). Byes still go to the top record
  seeds. With a points spot, nobody is marked eliminated until the season
  ends, because points for has no ceiling; say "dead in N of 20,000" instead.
- **Clinched / Eliminated** come from a win-bounds check, not the
  simulation, so they're certain. A team at 0.0% that isn't marked
  eliminated still has a mathematical path; say so rather than calling it
  dead.

Run it with `--seed` so the numbers on the page are reproducible, and save
the input next to the page:

```
.venv/bin/ff-playoff-odds --espn --dump pages/fh-fall-08/playoffs-input.json --seed 1
.venv/bin/ff-playoff-odds pages/<league>/playoffs-input.json --seed 1 --json
```

The ESPN MCP server also has a `playoff_picture` tool with the same table.

For "What to watch", `fantasy_core.playoffs.swing(data, week, home, away,
seed=1)` reruns the simulation with that game decided each way and returns
every team's odds for both results ("Tets 83% with a win, 52% with a
loss"). Run it for each remaining game between bubble teams, or a bubble
team and a contender, and quote those numbers rather than guessing.

## Step 1: ESPN league

`ff-playoff-odds --espn` pulls everything from the API: weekly scores,
records, PF/PA, the remaining schedule, playoff spots and the tiebreaker.
ESPN gives the top 2 seeds a bye in a 6-team bracket; check that against the
league's settings page if the bracket looks unusual.

## Step 2: Yahoo leagues (claude-in-chrome, per league)

The Yahoo API rejects this app ("not authorized"), so scrape. Load the
browser tools as in `fantasy-preview`.

1. **Standings**: `navigate` to
   `https://football.fantasysports.yahoo.com/f1/<league_id>` and
   `get_page_text`. That gives every team's W-L-T, PF and PA. This alone is
   enough for odds (see the standings-only input below).
2. **Playoff settings**: `https://football.fantasysports.yahoo.com/f1/<league_id>/settings`:
   number of playoff teams, playoff start week (so the regular season ends
   the week before), byes and the tiebreaker.
3. **Remaining schedule**: each team's remaining opponents for the rest of
   the regular season, from the team's page or the league's matchups page
   for each remaining week. The first run should confirm which Yahoo page
   gives this most cheaply and **write the working URL into this step**, as
   `fantasy-recap` did for the `mid1`/`mid2` matchup route.
4. **Weekly scores (better odds, optional)**: every team's score for each
   played week, from the per-matchup route `fantasy-recap` documents
   (`/f1/<league_id>/matchup?week=<N>&mid1=<a>&mid2=<b>`) or a weekly
   scoreboard page. With them you get all-play records, last-3 form and a
   real week-to-week spread. Without them, say on the page that the odds
   use season averages only.
5. Check each team's summed weekly scores against its PF from the standings
   before trusting any of it (the transcription warnings in `fantasy-recap`
   apply here too).

Write the input JSON by hand (shape documented at the top of
`fantasy_core/playoffs.py`). Standings-only teams look like:

```json
{"name": "Team A", "wins": 7, "losses": 4, "ties": 0,
 "points_for": 1301.2, "points_against": 1188.4}
```

and with weekly scores add `"scores": [112.3, 98.1, ...]`, in week order,
for every team (it's all or nothing per league).

## Step 3: Build and publish the page

Same visual system as the other reports (dark newsprint look, Special Elite
+ Source Serif 4 + JetBrains Mono) and the league's accent color, so the
three reports read as one family. Plain static HTML, no artifact runtime.
Start from the league's latest recap page for the `<head>` and CSS.

Sections:
1. Masthead: "The Bubble Watch", league name, "after week N of M", how many
   spots and byes.
2. A banner for the biggest story: the best team in real terms that's at
   risk, a lucky team about to get found out, or a race for the last spot.
3. **The Board**: one table of every team, ordered by playoff odds, with
   Record, PF, All-Play, Luck chip, SOS, Proj. W, Playoff % and Bye %, plus
   a tier chip (`CLINCHED`, `LOCK` 90%+, `LIKELY` 65%+, `BUBBLE` 35%+,
   `LONG SHOT` 10%+, `ON LIFE SUPPORT` under 10%, `ELIMINATED`). Draw a cut
   line under the last playoff spot as it stands today (by current seed,
   using `seed_order`, not by odds). In a points-spot league, tag the
   points seed and add a "Via PF" column, and write the points race as its
   own story (who leads it and by how much).
4. **The Cases**: one card per team, 3–4 sentences, grounded in its numbers:
   how it got here (all-play vs. actual record, any luck), what's left
   (SOS, who it plays), and the verdict. Name the specific games that decide
   it ("Week 13 against X is the season"). For clinched teams, talk seed and
   bye; for eliminated ones, spoiler duty.
5. **What to watch**: the remaining games with the most playoff stakes
   (both teams on the bubble, or a bubble team against a contender).
6. Footer: how the odds work in one or two sentences (simulated 20,000
   times, seeds by record then points for), and which data was used (Yahoo:
   standings only, or full weekly scores).

For the `reserved` leagues, keep the tier names but soften the copy; for
`uncensored`, `ON LIFE SUPPORT` can be a eulogy.

Same mobile rules as `fantasy-recap`: keep the board table's `min-width`
around 480px, shorten headers ("Proj W", "Bye"), and add the 480px
`@media` padding rule.

## Publishing

```
.venv/bin/ff-publish pages/<league>/playoffs.html --league <league> --kind playoffs --season 2026 --week <last completed week>
```

The stable link to share is `https://ff.pmcd.dev/<league>/playoffs/`; past
editions stay at `/<league>/playoffs/<season>/<week>/`. Give the user the
`latest` link it prints.

## Tone calibration reminder

Every line should rest on a number from the table: all-play record, luck,
SOS, odds. Check the league's tone first.
