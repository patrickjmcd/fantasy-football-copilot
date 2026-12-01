---
name: fantasy-preview
description: >
  Generate this week's "The Morning Line" fantasy football preview page for
  all three of the user's leagues (one ESPN via MCP tools, two Yahoo via
  claude-in-chrome browser scraping). Use when the user asks for a weekly
  preview, matchup forecast, "the line", or to update/refresh the Morning Line
  for any or all of their leagues.
---

# Fantasy Football Weekly Preview ("The Morning Line")

Produces a forward-looking preview page per league: projected matchup
spreads, per-matchup breakdowns, and current waiver-wire activity. Companion
piece to the `fantasy-recap` skill (that one looks backward at the completed
week; this one looks forward at the upcoming one).

**No "Waiver Watch" section** — the user doesn't want these pages
surfacing good available players to the rest of the league. Don't pull
top-available-player data for this purpose and don't add this section back.

**Audience is the league, not the user.** These pages get shared with
every manager, not read privately — write and structure them that way:
- No second person ("your team", "your lineup", "you"). Every team,
  including the user's, gets referred to by name only, in third person.
- Don't visually highlight the user's own team (the registry's "My Team
  Name" column): no bold or accented row, no `class="me"`, no "(you)"
  marker, no pinning it to the top. It sits in tables and rankings exactly
  like every other team.
- Cover the whole league: every matchup and every team gets real
  attention. Never cut detail from the user's own matchup card to even
  things out. If one card has a player-level breakdown, bring the others
  up to it where the data allows, rather than stripping that one down.
  The Game of the Week is picked by projected spread and gets full detail
  whichever two teams are in it.

## League registry

Real league IDs, team IDs, display names and tone
live in `.claude/skills/fantasy-leagues.local.md` — **gitignored, never
committed**, so this skill file stays shareable without leaking anyone's
private league data. Read that file first. It has one entry per league,
keyed by the **league ID**: the league's name as a lowercase slug. The same
ID is the `--league` value for `ff-publish` and the league's URL on
ff.pmcd.dev, so it's the one name for a league everywhere. The three
leagues this skill always operates on:

- **`fh-fall-08`** (FH Fall 08') — ESPN, via MCP tools (`.env` `ESPN_LEAGUE_ID`/`ESPN_TEAM_ID`).
- **`bwdg-boolean-brigade`** and **`mcdonagh-football-league`**
  — Yahoo, via claude-in-chrome browser scraping (no API access).

Never rename an ID: it would start a new archive on the site and break the
shared links. A new league gets a new ID built the same way (lowercase,
letters/digits/dashes, at most 32 characters).

Each league has a **tone**: `uncensored` (full roast voice, profanity OK when
grounded in real numbers) or `reserved` (dial it back — wit and light snark
fine, no profanity, nothing personal). Always check the local file's tone
value per league before writing a word of prose for that league.
The tone steers the writing only: never print it on the page (no
"Uncensored" or "Reserved" in the masthead or anywhere else).

If `.claude/skills/fantasy-leagues.local.md` doesn't exist (fresh clone, new
machine), ask the user for each league's name (for its ID), platform, platform
league ID, their team ID, display name, team count/ruleset notes, and tone, then create the file
from their answers using the template at its bottom — don't guess or invent
IDs.

## Publishing — the fantasy pages server (ff.pmcd.dev), not artifacts

Pages are served by this repo's own web server (`fantasy_web/`, deployed on
the homelab at **https://ff.pmcd.dev**), not by Claude artifacts. Write each
league's page to a local HTML file (keep the working copies in
`pages/<league>/<kind>.html`, which is gitignored), then upload it:

```
.venv/bin/ff-publish pages/fh-fall-08/preview.html --league fh-fall-08 --kind preview --season 2026 --week <N>
```

`--league` is the league ID from the registry (`fh-fall-08`, `bwdg-boolean-brigade`,
`mcdonagh-football-league`). Each upload is stored per week, and the
newest week is always served at the stable link
`https://ff.pmcd.dev/<league>/preview/`. That's the link to share,
and it doesn't change week to week. Past weeks stay at
`/<league>/preview/<season>/<week>/`, and `https://ff.pmcd.dev/<league>/`
lists them all. Re-running `ff-publish` for the same week
replaces that week's page. `ff-publish` reads `FF_WEB_TOKEN` (and optionally
`FF_WEB_URL`) from `.env`; if it's missing, ask the user for it rather than
skipping the upload. The page's `<title>` is what the site index shows, so
give every page a descriptive one (league name, edition, week).

Pages must be self-contained HTML (inline CSS/JS; web fonts from a CDN are
fine). The site is public but `noindex`, so treat it like a shared link.

## Step 1 — ESPN league (MCP tools + direct client script)

1. Load the deferred `mcp__espn-draft__*` tools if needed: `ToolSearch`
   `select:mcp__espn-draft__league_lineup_report,mcp__espn-draft__week_transactions,mcp__espn-draft__waiver_targets,mcp__espn-draft__best_available,mcp__espn-draft__my_roster`.
2. For matchup projections with full lineup + injury/bye detail (richer than
   the MCP tools alone expose), run a python one-off against the repo's own
   client, e.g.:
   ```
   cd <repo> && .venv/bin/python -c "
   from mcp_espn import client
   league = client._connect()
   week = league.current_week
   target_week, recaps = client.get_league_weekly_recaps(week=week)
   # sum projected_points of started results per team, pull top starters,
   # injury_status, bye_week — see prior session's script for the exact shape
   "
   ```
3. Pull this week's transactions + grades via `client.get_week_transactions`,
   `client.get_transaction_value_levels`, `client.get_all_team_rosters`, and
   `fantasy_core.grade_transaction` (mirrors what `week_transactions` MCP tool
   does, but grab the raw `TransactionGrade.reasons` for prose).
4. Rank all matchups by projected margin ascending; band spreads as: `<3`
   TOSS-UP, `3–6` LEAN, `6–10` COMFORTABLE, `>10` LOPSIDED (use a 4th band
   only if margins actually exceed 10; a 3-band system is fine for a tighter
   week).
5. Pull full-league standings (every team's W-L-T, PF, PA) for the Power
   Rankings section (see Step 3) — `league.teams` from the connected `League`
   object already carries `.wins`/`.losses`/`.points_for`/`.points_against`
   per team; no extra MCP call needed.

## Step 2 — Yahoo leagues (claude-in-chrome, repeat per league)

Load browser tools if deferred: `ToolSearch`
`select:mcp__claude-in-chrome__tabs_context_mcp,mcp__claude-in-chrome__navigate,mcp__claude-in-chrome__computer,mcp__claude-in-chrome__read_page,mcp__claude-in-chrome__tabs_create_mcp,mcp__claude-in-chrome__tabs_close_mcp,mcp__claude-in-chrome__get_page_text,mcp__claude-in-chrome__find,mcp__claude-in-chrome__browser_batch`.

1. `tabs_context_mcp{createIfEmpty:true}`, then `navigate` to
   `https://football.fantasysports.yahoo.com/f1/<league_id>` and
   `get_page_text`. If it doesn't show the user's team name/league (login
   expired), tell the user to log into Yahoo Fantasy in Chrome and stop —
   don't attempt Yahoo credential entry yourself.
2. This single page gives you, in one shot:
   - **All matchups for the current week** with projected totals per side
     (pre-kickoff — actual points show as 0.00 until games start).
   - **Full standings**: W-L-T, PF, PA, Streak, season waiver-move count —
     this is also the full-league data source for the Power Rankings
     section (see Step 3), so there's no separate pull needed for it.
   - **Recent Transactions** (last ~5 — too thin to build the Wire section
     from; it cuts off mid-week and will silently drop a manager's moves
     that happen to fall just past the 5th slot. Always use step 3 instead).
3. Navigate to `https://football.fantasysports.yahoo.com/f1/<league_id>/transactions`
   for the real transaction log (paginates 25 at a time — "Previous
   25/Next 25" — pull enough pages to cover back through the cutoff below).
   **Include every transaction from every team back to a clear date
   cutoff** (the last time this preview ran for this league, or — if
   unknown — back through the last ~5 days of waiver activity), not just
   the first N rows. A single team can easily have 2-3 moves logged within
   minutes of each other (overnight waiver processing); the goal is every
   team that transacted, with every move each one made, not a fixed row
   count. Before writing the Wire table, count distinct teams in your pulled
   data and sanity-check that against the standings page's own "Moves"
   column for each team — if a team's move count looks right there but
   isn't represented at all in what you're about to write, you've truncated
   too early. Yahoo doesn't expose a VOR/replacement-level grade like the
   ESPN pipeline does — write qualitative "take" commentary per move
   instead, grounded in name recognition and roster fit you can infer (e.g.
   "cut a clear starter for a questionable bench piece"). Never invent a
   numeric grade for Yahoo moves.
4. For the Game of the Week's matchup only (closest projected spread, picked
   in Step 3 — not necessarily the user's own team), pull full
   starter-by-starter detail by navigating to
   `https://football.fantasysports.yahoo.com/f1/<league_id>/matchup?week=<N>&mid1=<teamA>&mid2=<teamB>`
   (query-param form, works for any two teams in the league — see
   `fantasy-recap`'s scope note for why the `<league_id>/<team_id>/matchup`
   path form is a dead end that always resolves to the user's own team
   regardless of the id given, so don't use that form here). Get team ids
   once from the league home page's team-name links (see `fantasy-recap`).
   Every other matchup gets the same team-level prose-note treatment, built
   from standings and transactions — no stat list, regardless of whether
   the user's own team is playing in it. Don't burn extra page loads pulling
   full lineups for games that don't need them.
6. Close any tab you opened with `tabs_close_mcp` when done with that league.

## Step 3 — Build and publish the page

**Look: the broadcast theme**, shared by all three reports (this one, Roster Malpractice and The Bubble Watch)
and the site itself. Build the page with `fantasy_web.theme`:
`page_head(title, league_name, accent)` writes the whole `<head>` (the
`ff:league` / `ff:accent` meta tags the site index reads, the Barlow
fonts and `fantasy_web/static/ff.css` inlined, so the archived edition keeps
its look) and opens `<div class="bc-wrap">`; `top_bar(slug, league_name,
label)` is the network bug; `page_foot(footer_html)` closes the page. Use
the theme's components rather than new CSS (they're listed at the top of
`ff.css`; `fantasy_web/bubble.py` shows them all in use):
`.bc-hero` (kicker, title with one `.hl` word, sub, `.bc-meta` chips) for
the masthead; `.bc-lower` (tab + headline + paragraph) for the banner;
`.bc-ticker` for quick facts; `.bc-section` headers; `.bc-tiles` for headline
numbers; `table.bc-table` in `.bc-table-wrap` (`.rank`, `.team`, `.num`,
`.big`; add `.wide` / `.xwide` to columns that can hide on phones; `.bar`
for one-hue magnitude bars); `.bc-chip` (`good`, `info`, `warn`, `bad`,
`mute`, `gold`; always with text, never colour alone); `.bc-cards` /
`.bc-card` for per-team or per-matchup cards and `.bc-matchups` /
`.bc-matchup` for head-to-head pairs. League accents: fh-fall-08 `#e4572e`,
bwdg-boolean-brigade `#19b5a5`, mcdonagh-football-league `#8b5cf6` (keep
them the same every week).

Sections, in order:
1. Masthead (title + league name/week/team-count meta).
2. "Game of the Week" banner — closest projected spread, with a one-line hook
   from real data (a transaction, a bench situation, a streak).
3. A short "flip-note"/wire-watch callout — one or two sentences flagging
   something worth tracking (a repeated past mistake, a hot roster).
4. "The Line" table — all matchups ranked tightest-spread-first, with a
   TOSS-UP/LEAN/COMFORTABLE(/LOPSIDED) read chip.
5. "Power Rankings — Full League" — every team, ranked by standings, with
   columns Record / PF / PA / **Pyth. W** / **Luck**. Use the standard
   Pythagorean win expectation (exponent 2, the common fantasy-football
   convention — NFL itself uses ~2.37, but 2 is simpler and standard for
   fantasy):
   ```
   exp_win_pct = PF**2 / (PF**2 + PA**2)
   exp_wins    = exp_win_pct * games_played
   luck        = actual_wins - exp_wins
   ```
   Show `exp_wins` rounded to 1 decimal in the "Pyth. W" column. Show `luck`
   rounded to 1 decimal, signed, in the "Luck" chip (reuse `.read-chip`):
   `read-LUCKY` (green/`.grade-a`) when `luck >= 0.5`, `read-UNLUCKY`
   (red/`.grade-f`) when `luck <= -0.5`, otherwise `read-NEUT` (muted) — show
   the actual number in every chip, not a bare word, so the table stays
   honest about magnitude. Lead the section with a one-sentence `flip-note`
   naming the standout case(s) by their actual luck value — pick whichever
   teams the numbers actually flag, third person, same as every other team
   in the report (don't repeat a stale narrative from a previous, cruder
   version of this section — recompute fresh every week).
   This section is pure standings arithmetic (record + points-for/against),
   so it's safe to publish even though these pages are league-visible —
   it never tips off a roster move or available player the way a
   waiver-watch section would (see the "No Waiver Watch" note above — don't
   blur that line by sneaking player-level detail into this section).
6. "Matchup Files" — one card per game. Two-column sides where you have
   player-level detail (ESPN: every game; Yahoo: only the Game of the Week
   gets a stat list — every other matchup gets a prose note per side,
   regardless of whether the user's own team is in it). Write each side's
   "moves this week" note from the same transaction data that feeds the
   Wire section (item 7) — build them from one shared data pull, not two
   separate passes, or they will drift out of sync (a team's card saying
   "no moves this week" while the Wire table lists three for that same
   team is exactly the kind of bug a reader will catch immediately).
7. Wire/transactions section — ESPN gets real letter grades; Yahoo gets
   qualitative takes. See Step 2 item 3 for how to pull the complete list
   — don't silently truncate to whatever a thin "recent transactions"
   widget happens to show.
8. Footer with a data-source/scope caveat (Yahoo editions: no VOR grading,
   scraped from the site not the API) and the spread-band legend.

These are plain static HTML pages: no artifact runtime or capabilities. The
`artifact-design` skill is still useful as general design guidance if it's
available, but nothing here needs the Artifact tool.

**Mobile**: the theme handles phones (it hides `.wide` columns under 640px
and `.xwide` under 420px, wraps long team names, and stacks the cards), so
put season-detail columns in `.wide`/`.xwide` and keep each table to about
six visible columns. Preview at 375px wide in the browser pane before
publishing: no page-level horizontal scroll.

Publish each file with `ff-publish` (see Publishing above) so the link stays
the same every week, then give the user the `latest` link it prints.

## Tone calibration reminder

Ground every line in a real number from this week's data — never fabricate a
stat, a grade, or a "started X over Y" claim you didn't actually verify.
Check each league's tone in `fantasy-leagues.local.md` before writing: a
`reserved` league stays clean-ish and playful over profane; only an
`uncensored` league can run hot.
