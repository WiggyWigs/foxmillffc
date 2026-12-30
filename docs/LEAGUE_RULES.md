# FMFFC League Rules

The rules every stats computation and write-up on this site must follow. Read this before changing anything in `scripts/`, the page JS, or `recap_criteria.json`.

If the code and this file disagree, stop and ask Greg. Do not change either one to match the other on your own.

## 1. Data handling

* All career stats come from the raw game log only. Never hand-edit `stats.json`. It is always regenerated from the full game log.
* A mid-season correction means a full rebuild from the complete, corrected CSV, not an incremental patch.
* The manager's name is the key for everything. `manager_roster.json` validates names, but an unknown name is a warning, not a failure (ESPN handles typos upstream).
* Never edit anything under `*/data/` by hand. Data files are written only by the workflows.

## 2. CSV format

* Columns: `Year, Week, Away Team, Home Team, Away Score, Home Score, Away Manager, Home Manager`
* Weeks `1`–`14` are the regular season.
* `P1` = Quarterfinal, `P2` = Semifinal, `P3` = Championship.

## 3. Manager Legacy Score

Formerly the Manager Score Index. The code and data still use the key `msi`.

```
Legacy Score = 2.0 × (playoff appearances / seasons)
    + 1.5 × (regular-season win %)
    + 1.3 × (championships / seasons)
    + 1.0 × (points titles / seasons)
    + 0.8 × (playoff win %)
    + 0.5 × (runner-ups / seasons)

```

* Average Joe Line: 2.383

## 4. Win percentage

* Win % = wins ÷ (wins + losses + ties).
* A tie is not a win and not half a win. It counts as a game played with no win, so it lowers win %.
* This applies everywhere win % appears: standings, career stats, Legacy Score, head-to-head, power rankings, Luck Factor and the playoff-probability model.

## 5. Standings

* Sorted by win %.
* Tiebreak 1: head-to-head, using pure pairwise comparison among only the tied managers.
* Tiebreak 2: if any pair is unresolved or win counts still tie, use total points scored for the whole tied group. Never use the group's aggregate win %.
* For a tie of 3 or more managers, head-to-head is used only if every pair in the group has played each other the same number of times. If not (for example, two of them met twice and the others once), skip head-to-head and go straight to total points for the whole group. This matches ESPN.

## 6. Streaks

* Streaks carry across season boundaries.
* Playoff games are skipped entirely. They neither extend nor break a streak.
* Only managers active in the current season are shown in current-streak displays.

## 7. Power rankings

* Luck Factor = actual win % minus breakdown win %. (The data field is still named `schedule_difficulty`.)
* A lower value means unluckier: fewer wins than the manager's scoring earned. The lowest value (unluckiest) earns the most power-ranking points.
* Within each category (win %, points scored, Luck Factor), tied managers share the average of the positions they occupy. Example: two managers tied for 2nd in win % each get the points for position 2.5.
* Final rank (after all category points are added up): competition-style. Tied totals share a rank and the next manager skips ahead.
   * The table shows the shared rank on the first tied row only and leaves the other tied rows blank (1, blank, 3).
   * Tied managers are listed alphabetically by name.
   * The manager pop-up shows the shared rank for every tied manager (both show "Rank #1").

## 8. Record Books leaderboards

* Ranks are competition-style: tied values share the rank of the first row with that value, and the next row skips ahead. The shared rank is shown on the first tied row only; the other tied rows are blank (1, blank, 3), matching `tieAwareRanks()` in `records.js`.
* The "Welcome to the Record Books" write-ups must use the same ranks as the Record Books page. When a mark ties one from an earlier season, the sentence says "tied for".
* "Welcome to the Record Books" covers every table on the Record Books page except Games Scored Above 125 / Below 100, for the most recent regular-season week:
   * Highest / Lowest R/S Game Scores (Top 15 / Bottom 15): any game from this week on the list.
   * Highest / Lowest Playoff Game Scores (Top 5 / Bottom 5): any game from the most recent playoff week on the list, while the playoffs are the latest games.
   * Highest / Lowest Average R/S Score (Top 10 / Bottom 10): only once the Week 14 results are in, when the averages are final. Every one of this season's averages on the list is mentioned then. Never during the season, since averages change every week.
   * Games Scored Above 125 / Below 100: never mentioned (the rates move every week).
   * Longest R/S Winning / Losing Streaks and Longest R/S Streak Over / Under 100 Points (Top 5): see the next rule.
   * 25th career win / loss.
* An active streak (win, loss, over 100, under 100) is mentioned only when its place on the Top 5 changes: it enters the list, moves to a new rank, or gains or loses a tie (tied 3rd → 3rd, 3rd → tied 2nd). A streak that grows but keeps the same place is not mentioned again.

## 9. Playoff Probability

* Shown starting after Week 3.
* Each record starts from its historical playoff rate (past teams with the same record after the same week).
* A better record never starts below a worse one. If the history puts them out of order (e.g. 2-2 above 3-1), the worse record is first lowered to the better record's rate, then the better record gets +5% and the worse record −5%. The points and schedule bonuses below are applied after this, so individual managers can still cross.
* For managers with identical records, bonus points are computed from total points (not per-game averages):
   * Points gap over 15 / 30 / 45 / 60 / 75 earns +1% / 2% / 3% / 4% / 5% (max 5%).
   * Schedule-difficulty gap over 4 / 7 / 10 / 13 / 16 points earns +1% / 2% / 3% / 4% / 5% (max 5%).
* Remaining strength of schedule: when the full remaining ESPN schedule is available, the rest of the regular season is simulated 10,000 times on that schedule.
   * Each week a team scores a random draw around its expected score: its scoring average this season, counted as if it had 4 more games at the league average. The size of the weekly swing is measured from every past regular-season game.
   * Each simulated season is ranked with the real standings rules (win %, then the head-to-head tiebreak). A manager's simulated odds are the share of seasons in which they finish in the top 6.
   * The final number blends the simulation with the historical number above. The simulation's share grows from 50% after Week 3 to 100% after Week 13 (85% after Week 10).
   * A fixed random seed per season and week, so re-running a week gives the same numbers.
   * Without a valid remaining schedule, the simulation is skipped and the historical number is used alone.
   * Backtested on 2023-2025 (each season scored with a historical model built only from the other seasons): the blend beat the history-only odds in every season and every part of the season.
* A manager who has mathematically clinched shows Clinched (bold, treated as 100%), even if a rival has more points or a harder schedule.
* A manager who is mathematically eliminated shows Eliminated (treated as 0%).
* Everyone else is capped at 99%. Never show 100% unless clinched.
* Clinching and elimination are determined from the full remaining ESPN schedule, not just current records.

### Playoff Paths and Path to a Bye

* Current Season page, after Weeks 11, 12 and 13 (Path to a Bye after Weeks 12 and 13 only): one row per team that can still make the top 6 (or the top 2), including teams only alive through a points tiebreaker.
* Exact, not simulated: every win/loss combination of the remaining regular-season games on the ESPN schedule, ranked with the standings rules above (win %, head-to-head among the tied teams, then total points). A combination where a team's place depends on total points counts as a tiebreaker, neither in nor out.
* Each line covers a set of the team's own results and says CLINCHED, ELIMINATED, "only alive through a total-points tiebreaker", or "needs N of [teams] to finish below W wins": in without a tiebreaker if so; the list is every team that can still reach W wins.
* With one week left, each line that can end in a tie at the cutoff lists "Head-to-head settles it" (who it's tied with and whether it wins) and, for ties head-to-head can't settle, "Comes down to points": every team it could be tied with and the current points gap (outscore the ones ahead by more than the gap; don't get outscored by the ones behind by more than the gap). A line reading "only gets in through a tiebreaker" has no way in without one.
* With one week left, each team's card leads with two lines and folds every scenario under "Every scenario": **Easiest path**, the fewest results (its own plus other games) that guarantee it a spot (counting any tie head-to-head settles in its favor), the likeliest set when several are as short; and **Hardest path**, the likeliest way it ends up in a total-points tiebreaker, with who it's tied with and the gaps going in. Only points ties count here: a tie head-to-head settles in its favor is simply "in" (and counts toward the easiest path), one it loses is "out". A third line, **If you lose**, says what a loss leaves: still in; in for sure if certain other results go its way (the fewest such results); only a tiebreaker (the likeliest one); or out. Likelihood weights each game by the two teams' breakdown win % so far. Key game is left off that week (one game left).
* Key game: of the team's remaining games, the one where a win instead of a loss adds the most combinations where they're in without a tiebreaker (every other game a coin flip).

## 10. Weekly recap content

### Thanksgiving

Thanksgiving is the fourth Thursday of November. By the date the update runs (Eastern time), every narrative also gets Thanksgiving humor (pilgrims, stuffing, tryptophan, family dinner drama, ...), tied to real facts, a line or two, with every other rule still applying:

* From the Monday of Thanksgiving week through Thanksgiving Day, it looks ahead to the holiday (`scripts/narrative_tone_thanksgiving.txt`).
* From the day after Thanksgiving through the Sunday of the following week, it looks back on it (`scripts/narrative_tone_after_thanksgiving.txt`).

### Impact Game (Previous Weekend Recap)

* Always the smallest-margin game of the most recently completed regular-season week.
* Picked by code. Claude only writes the recap.

### Honorable Mention

Picked by code, never the same game as the Impact Game:

1. Among games where both managers are top 6 in the standings, the closest margin.
2. Otherwise, the next-closest game, if its margin is under 15 points.
3. Otherwise, the week's biggest blowout, with the write-up focused on any team that scored 150+ or under 100.

### Game of the Week

* The selection rules for each week live in `scripts/recap_criteria.json`. Edit that file to change them.
* Claude picks the matchup from those rules. A separate call writes the preview.

### Rules for all write-ups

* Use only the facts provided. Never invent players, stats or history.
* Every number states its scope in the sentence ("this season", "career", "all-time").
* Point totals are written as "X points". Percentages are written as "X%". Win percentages become "a 68.2 winning percentage", never a raw decimal.
* Playoff odds may only be mentioned by citing both last week's and this week's numbers. Otherwise don't mention them.
* No week-over-week odds trend when one week used the season simulation and the other didn't: the change is the method, not the team.
* Don't describe one manager as luckier or unluckier than another unless their Luck Factor values differ by at least 15 percentage points. It is always written as a percentage with its sign (e.g. +22.1%), never a decimal. Luck Factor never describes a schedule as hard or easy.
* Don't mention a scoring average until a manager has played at least 2 games, or Luck Factor until at least 3 games.
* Career playoff and championship counts are only used for roasting once a manager has at least 3 complete seasons.
---

## 11. Dynasty status

Computed in the browser by `dynasty.js` (Hall of Champions page). Hidden until `DYNASTY_RELEASED` is set to `true`; add `?preview=1` to the URL to see it.

**Points per season**

| Result | Points |
|---|---|
| Championship | 6 |
| Runner-up | 4 |
| Made playoffs | 2 |
| Points title (most regular-season points) | +3 |
| Division title | +2 |
| 2nd in regular-season points | +1 |
| 10th / 11th / 12th in final regular-season standings | -1 / -2 / -3 |

- Championship, runner-up and playoffs don't stack: only the highest one counts. Everything else is added on top.
- 7th, 8th and 9th place score 0.
- **Repeat championship bonus:** +6 for each championship after the first in the span being scored, so every repeat counts double. Two championships add 6, three add 12.
- **The two teams with a first-round playoff bye are the division winners.** The game log doesn't record divisions, so use the byes.
- Final standings use the tiebreakers in section 5.

**Becoming a dynasty:** after a season ends, take the manager's best span of three or four consecutive seasons ending with that season. The span must have all of:
- 20 or more points
- at least 1 championship
- at least 3 playoff appearances

**Keeping it:** retest after every season. A dynasty lasts as long as the manager keeps passing, with no maximum length.

**Grace year** (shown publicly as **"Under Pressure"**):
- Failing the test once doesn't end a dynasty. It starts a one-season grace year, and the dynasty is listed as "Under Pressure".
- Pass the full test the next season and the dynasty continues unbroken, with its original start date.
- Fail two seasons in a row and it's over, dated to the last season they passed.

**Starting a new one:** after a dynasty ends, a new one can only count seasons after the old one's end date. Two dynasties for the same manager never overlap.

**Dates:** a dynasty is dated from the first season of the span that first qualified.
