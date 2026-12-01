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
(Roster Malpractice), with the same leagues, tone rules and broadcast look. Most useful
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
  points for, unless the input says `"tiebreaker": "head_to_head"`: then
  ties go to head-to-head record among the tied teams, then points for
  (Yahoo's "Best regular season record vs opponent wins"; it needs each
  team's `opponents` alongside `scores`). Check every league's setting and
  name the tiebreaker on the page.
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
.venv/bin/python -m fantasy_core.playoffs_cli --espn --dump pages/fh-fall-08/playoffs-input.json --seed 1
.venv/bin/python -m fantasy_core.playoffs_cli pages/<league>/playoffs-input.json --seed 1 --json
```

(`ff-playoff-odds` is the same command once the package is reinstalled.)

**A week still in progress** (Monday night, stat corrections): count a game
as played only once its result is decided, and put any game that isn't in
`remaining` with no winner. Two clean options: (a) every result is decided,
so use the week's scores and say on the page that a score may still move a
little; (b) keep scores through the last final week and list the
in-progress week in `remaining`, with `"winner"` set on the games already
decided. With (b), pass the decided results to the renderer's
`display_extra` so the board's records include them, and mark the teams
still playing (`live`). Say which on the page, and republish once the week
is final.

The ESPN MCP server also has a `playoff_picture` tool with the same table.

For "What to watch", `fantasy_core.playoffs.swing(data, week, home, away,
seed=1)` reruns the simulation with that game decided each way and returns
every team's odds for both results ("Tets 83% with a win, 52% with a
loss"). Run it for each remaining game between bubble teams, or a bubble
team and a contender, and quote those numbers rather than guessing.

## Step 1: ESPN league

`playoffs_cli --espn` pulls everything from the API: weekly scores,
records, PF/PA, the remaining schedule, playoff spots and the tiebreaker.
ESPN gives the top 2 seeds a bye in a 6-team bracket; check that against the
league's settings page if the bracket looks unusual.

## Step 2: Yahoo leagues (claude-in-chrome, per league)

The Yahoo API rejects this app ("not authorized"), so scrape. Load the
browser tools as in `fantasy-preview` (include `javascript_tool`).

1. **Standings**: `navigate` to
   `https://football.fantasysports.yahoo.com/f1/<league_id>` and
   `get_page_text`: every team's W-L-T, PF and PA, for the checks in step 4.
2. **Playoff settings**: `https://football.fantasysports.yahoo.com/f1/<league_id>/settings`:
   the "Playoffs:" line (number of teams and playoff weeks, so the regular
   season ends the week before), "Playoff Tie-Breaker" and reseeding. Byes:
   a 6-team bracket over 3 weeks gives the top 2 a bye; 4 teams over 2
   weeks, none.
3. **Every week's matchups, scores and the remaining schedule** from one
   route: `https://football.fantasysports.yahoo.com/f1/<league_id>?matchup_week=<N>&module=matchups`.
   Navigate to it for each week (fetching it from page JS returns a stub, so
   navigate) and run this with `javascript_tool`. It returns `[team, score,
   opponent_score, opponent]` per game; returning raw HTML gets blocked
   because of the URLs inside it:

   ```js
   JSON.stringify([...document.querySelectorAll('#matchupweek li.Listitem')].map(l=>{const t=l.textContent.replace(/\s+/g,' ').replace('View Matchup ','').trim();const m=t.match(/^(.*?) \d+-\d+-\d+ \| \d+\w+ ([\d.]+) [\d.]+ vs ([\d.]+) [\d.]+ (.*?) \d+-\d+-\d+ \| \d+\w+$/);return m?[m[1],+m[2],+m[3],m[4]]:t.slice(0,100)}))+' '+(document.querySelector('#matchupweek').textContent.match(/(Final results|In progress|Not started yet)/)||[''])[0]
   ```

   Each side shows its score then its projection; the regex keeps the
   scores. For future weeks the scores are 0 and only the pairings matter.
   For a week "In progress", capture the projections too (the `[\d.]+`
   after each score) to judge whether each result is already decided.
   Batch several weeks per `browser_batch` call (navigate + javascript_tool
   pairs).
4. **Check** each team's summed scores and wins against the standings'
   PF and W before trusting any of it (the transcription warnings in
   `fantasy-recap` apply). Yahoo mixes straight and curly apostrophes in
   team names (`Paddy's` in one league, `Paddy’s` in another): copy names
   exactly as scraped.
5. Close the tab when done.

Write the input JSON (shape documented at the top of
`fantasy_core/playoffs.py`) with `scores` and `opponents` for every team,
in week order, plus `"tiebreaker": "head_to_head"` when the league uses it.
If weekly scores can't be had, standings-only teams look like:

```json
{"name": "Team A", "wins": 7, "losses": 4, "ties": 0,
 "points_for": 1301.2, "points_against": 1188.4}
```

Weekly scores are all or nothing per league, and a head-to-head
tiebreaker needs them.

## Step 3: Build and publish the page

`fantasy_web.bubble.render(cfg)` builds the whole page on the broadcast
theme (`fantasy_web/theme.py`, `fantasy_web/static/ff.css`, inlined so the
archived edition keeps its look), from the odds plus the copy you write.
You write the words; it lays out the board, the odds bars, the cut line,
the cards and the matchups. Write a small build script in the scratchpad
that fills `cfg` (keys documented at the top of `fantasy_web/bubble.py`):
`slug`, `league_name` (display name), `accent` (fh-fall-08 `#e4572e`,
bwdg-boolean-brigade `#19b5a5`, mcdonagh-football-league `#8b5cf6`),
`data` (the input dict), `after`, `kicker`, `meta` chips, the lower third
(`lower_tab`, `lower_h2`, `lower_p`), `ticker`, `cases`, `games`,
`rules_caption`, `notes` and `footer`. Put team names into the copy through
variables, so the apostrophes match.

The copy:
1. **Lower third**: the biggest story. The best team in real terms that's
   at risk, a lucky team about to get found out, or a race for the last
   spot.
2. **Ticker**: three or four quick facts (the tiebreaker, hottest and
   coldest teams, anything unusual about the week).
3. **The Board** is generated: every team by current seed (record, then
   the league's tiebreaker), the odds bar, bye %, a tier chip (`CLINCHED`,
   `LOCK` 90%+, `LIKELY` 65%+, `BUBBLE` 35%+, `LONG SHOT` 10%+, `ON LIFE
   SUPPORT` under 10%, `ELIMINATED`), all-play, luck, SOS and PF, with the
   gold cut line under the last spot as it stands today. Points-spot leagues
   get a PF tag on the points seed and a "Via PF" column; write the points
   race as its own story (who leads it and by how much).
4. **The Cases**: one card per team, 3–4 sentences, grounded in its numbers:
   how it got here (all-play vs. actual record, any luck), what's left
   (SOS, who it plays), and the verdict. Name the games that decide it
   ("Week 13 against X is the season"). For clinched teams, talk seed and
   bye; for eliminated ones, spoiler duty.
5. **What to watch**: the remaining games with the most playoff stakes,
   each with its `swing` numbers. In a league whose top seeds are settled,
   compute bye swings too (`playoff_odds` with a `"winner"` fixed, reading
   `bye_pct`).
6. **Footer**: how the odds work in a sentence or two (20,000 simulations,
   seeds and tiebreaker) and which data was used.

Check every number in the copy against the odds and swing output before
publishing; the first drafts of these pages had several small errors
(streak lengths, "easiest schedule" claims, which team holds a tiebreaker).

For the `reserved` leagues, keep the tier names but soften the copy; for
`uncensored`, `ON LIFE SUPPORT` can be a eulogy.

Preview the page in the browser pane at desktop and phone (375px) widths
before publishing: no page-level horizontal scroll, and long team names
wrap.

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
