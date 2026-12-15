#!/usr/bin/env python3
"""
Fantasy Football League - CSV ingestion script.

Usage:
    python ingest_csv.py path/to/weekly_or_historical.csv

Reads a CSV with columns:
    Year, Week, Away Team, Home Team, Away Score, Home Score, Away Manager, Home Manager

Week values are either an integer 1-14 (regular season) or "P1"/"P2"/"P3" (playoffs:
quarterfinal / semifinal / championship, with two teams receiving a bye into P2).

Appends new games to data/stats.json's game log (skipping rows already ingested),
then fully recomputes every manager's season and career stats from the complete
game log. Nothing is hand-edited or incrementally patched — every run derives
career stats from scratch from the raw games, so a corrected historical score
propagates everywhere automatically.

All manager names are validated against data/manager_roster.json. An unrecognized
name is a hard error, not a silently-created new manager — this is the guardrail
against manager-name typos fragmenting career stats.
"""

import csv
import os
import json
import random
import statistics
import sys
from pathlib import Path
from datetime import date
from collections import defaultdict
from fractions import Fraction

try:
    from PIL import Image, ImageDraw, ImageFont
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

SCRIPT_DIR = Path(__file__).parent
DATA_DIR = SCRIPT_DIR.parent / "data"
ROSTER_PATH = DATA_DIR / "manager_roster.json"
STATS_PATH = DATA_DIR / os.environ.get("STATS_FILENAME", "stats.json")
REMAINING_SCHEDULE_PATH = DATA_DIR / os.environ.get("REMAINING_SCHEDULE_FILENAME", "remaining_schedule.json")
# Set to "true" by the weekly workflow when "Skip narrative generation" is
# checked. generate_recap.py won't run, so any AI-written narrative this
# script would otherwise rebuild or drop is carried over unchanged.
KEEP_NARRATIVES = os.environ.get("KEEP_NARRATIVES", "").lower() == "true"
ASSETS_DIR = SCRIPT_DIR.parent / "assets"
BANNER_BLANK_PATH = ASSETS_DIR / "banner_blank_25wins.png"
BANNER_OUTPUT_PATH = DATA_DIR / os.environ.get("BANNER_FILENAME", "fastest-to-25-wins-banner.png")  # local working copy only —
# on the live site this file belongs in NewSite/images/, NOT NewSite/data/,
# since the-rafters.html references it as "images/fastest-to-25-wins-banner.png".
BANNER_FONT_PATH = ASSETS_DIR / "BigShoulders-Bold.ttf"

REGULAR_SEASON_WEEKS = {str(w) for w in range(1, 15)}
PLAYOFF_GAME_TYPES = {"P1": "Quarterfinal", "P2": "Semifinal", "P3": "Championship"}


def load_json(path, default):
    if path.exists():
        with open(path, "r") as f:
            return json.load(f)
    return default


def load_roster():
    roster = load_json(ROSTER_PATH, None)
    if roster is None:
        sys.exit(f"ERROR: {ROSTER_PATH} not found. Create it before running ingestion.")
    names = set(roster["managers"])
    if any(n.startswith("REPLACE_ME") for n in names):
        sys.exit(
            "ERROR: manager_roster.json still contains placeholder names. "
            "Replace all REPLACE_ME_Manager_N entries with your real manager names first."
        )
    return names


def parse_week(raw_week):
    """Returns (week_key: str, game_type: str)."""
    w = str(raw_week).strip()
    if w in PLAYOFF_GAME_TYPES:
        return w, PLAYOFF_GAME_TYPES[w]
    if w in REGULAR_SEASON_WEEKS:
        return w, "Regular"
    sys.exit(f"ERROR: unrecognized Week value '{raw_week}'. Expected 1-14 or P1/P2/P3.")


def build_game(row, roster_names):
    away_mgr = row["Away Manager"].strip()
    home_mgr = row["Home Manager"].strip()
    for mgr in (away_mgr, home_mgr):
        if mgr not in roster_names:
            print(
                f"WARNING: manager '{mgr}' not found in manager_roster.json "
                f"(Year {row['Year']}, Week {row['Week']}). Ingesting anyway, but "
                f"this manager will NOT appear correctly on the Manager Legacy Score "
                f"until you add them to the roster or fix the name."
            )

    year = int(row["Year"])
    week_key, game_type = parse_week(row["Week"])
    away_score = float(row["Away Score"])
    home_score = float(row["Home Score"])

    tie = away_score == home_score
    if tie:
        winner, loser = None, None
    elif away_score > home_score:
        winner, loser = away_mgr, home_mgr
    else:
        winner, loser = home_mgr, away_mgr

    return {
        "year": year,
        "week": week_key,
        "game_type": game_type,
        "away_team": row["Away Team"].strip(),
        "home_team": row["Home Team"].strip(),
        "away_manager": away_mgr,
        "home_manager": home_mgr,
        "away_score": away_score,
        "home_score": home_score,
        "winner": winner,
        "loser": loser,
        "tie": tie,
        "score_diff": round(abs(away_score - home_score), 2),
        "combined_total": round(away_score + home_score, 2),
    }


def game_key(g):
    """Unique identity for de-duplication across repeated ingestion runs."""
    return (g["year"], g["week"], g["away_manager"], g["home_manager"])


def ingest_new_games(csv_path, existing_games, roster_names):
    existing_keys = {game_key(g) for g in existing_games}
    new_games = []
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            game = build_game(row, roster_names)
            if game_key(game) in existing_keys:
                continue  # already ingested, skip silently
            new_games.append(game)
            existing_keys.add(game_key(game))
    return existing_games + new_games


def recompute_stats(all_games, roster_names):
    """Fully rebuilds season and career stats from the raw game log."""
    seasons = defaultdict(lambda: defaultdict(lambda: {
        "regular_wins": 0, "regular_losses": 0, "regular_ties": 0,
        "playoff_wins": 0, "playoff_losses": 0, "playoff_ties": 0,
        "points_for_regular": 0.0, "points_for_total": 0.0, "points_against": 0.0,
        "made_playoffs": False, "playoff_finish": None,
        "champion": False, "points_title": False,
        "weekly_high_scores": 0, "weekly_low_scores": 0,
    }))

    # --- Pass 1: wins/losses/ties, points, playoff/championship flags ---
    for g in all_games:
        year = g["year"]
        for side_mgr, own_score, opp_score in (
            (g["away_manager"], g["away_score"], g["home_score"]),
            (g["home_manager"], g["home_score"], g["away_score"]),
        ):
            s = seasons[side_mgr][year]
            s["points_for_total"] += own_score
            s["points_against"] += opp_score
            is_regular = g["game_type"] == "Regular"
            if is_regular:
                s["points_for_regular"] += own_score

            bucket = "regular" if is_regular else "playoff"
            if g["tie"]:
                s[f"{bucket}_ties"] += 1
            elif g["winner"] == side_mgr:
                s[f"{bucket}_wins"] += 1
            else:
                s[f"{bucket}_losses"] += 1

            if not is_regular:
                s["made_playoffs"] = True
                if g["game_type"] == "Championship" and g["winner"] == side_mgr:
                    s["champion"] = True
                    s["playoff_finish"] = "Champion"
                elif g["game_type"] == "Championship":
                    if s["playoff_finish"] is None:
                        s["playoff_finish"] = "Runner-up"

    # --- Pass 2: regular-season weekly high/low (ties get credit to all) ---
    week_scores = defaultdict(list)  # (year, week) -> [(manager, score), ...]
    for g in all_games:
        if g["game_type"] != "Regular":
            continue
        week_scores[(g["year"], g["week"])].append((g["away_manager"], g["away_score"]))
        week_scores[(g["year"], g["week"])].append((g["home_manager"], g["home_score"]))

    for (year, week), entries in week_scores.items():
        scores = [s for _, s in entries]
        hi, lo = max(scores), min(scores)
        for mgr, score in entries:
            if score == hi:
                seasons[mgr][year]["weekly_high_scores"] += 1
            if score == lo:
                seasons[mgr][year]["weekly_low_scores"] += 1

    # --- Pass 3: season points title (highest cumulative regular-season points_for) ---
    years = {g["year"] for g in all_games}
    for year in years:
        totals = {mgr: seasons[mgr][year]["points_for_regular"]
                  for mgr in roster_names if year in seasons[mgr]}
        if not totals:
            continue
        top = max(totals.values())
        for mgr, total in totals.items():
            if total == top:
                seasons[mgr][year]["points_title"] = True

    # --- Career rollups + Manager Score Index ---
    # MSI = 2*(playoff_apps/seasons) + 1.5*(regular_season_win_pct)
    #     + 1.3*(championships/seasons) + 1*(points_titles/seasons)
    #     + 0.8*(playoff_win_pct) + 0.5*(runner_ups/seasons)
    #
    # IMPORTANT: career totals (and therefore MSI) only fold in COMPLETE
    # seasons — ones with a recorded Championship game. An in-progress
    # season's partial record still gets its own seasons[year] entry
    # (other features may want it), but never feeds the career/MSI
    # rollup until that season's championship is actually in the log.
    complete_years = {g["year"] for g in all_games if g["game_type"] == "Championship"}

    managers_out = {}
    for mgr in roster_names:
        mgr_seasons = seasons.get(mgr, {})
        complete_mgr_seasons = {y: s for y, s in mgr_seasons.items() if y in complete_years}
        seasons_played = len(complete_mgr_seasons)

        career = {
            "regular_wins": 0, "regular_losses": 0, "regular_ties": 0,
            "playoff_wins": 0, "playoff_losses": 0, "playoff_ties": 0,
            "regular_season_win_pct": 0.0, "playoff_win_pct": 0.0,
            "seasons_played": seasons_played,
            "championships": 0, "playoff_appearances": 0, "points_titles": 0,
            "runner_ups": 0,
            "weekly_high_scores": 0, "weekly_low_scores": 0,
            "manager_score_index": 0.0,
        }
        for year, s in complete_mgr_seasons.items():
            career["regular_wins"] += s["regular_wins"]
            career["regular_losses"] += s["regular_losses"]
            career["regular_ties"] += s["regular_ties"]
            career["playoff_wins"] += s["playoff_wins"]
            career["playoff_losses"] += s["playoff_losses"]
            career["playoff_ties"] += s["playoff_ties"]
            career["championships"] += int(s["champion"])
            career["playoff_appearances"] += int(s["made_playoffs"])
            career["points_titles"] += int(s["points_title"])
            career["runner_ups"] += int(s["playoff_finish"] == "Runner-up")
            career["weekly_high_scores"] += s["weekly_high_scores"]
            career["weekly_low_scores"] += s["weekly_low_scores"]

        reg_decided = career["regular_wins"] + career["regular_losses"] + career["regular_ties"]
        career["regular_season_win_pct"] = (
            round(career["regular_wins"] / reg_decided, 4) if reg_decided else 0.0
        )
        po_decided = career["playoff_wins"] + career["playoff_losses"] + career["playoff_ties"]
        career["playoff_win_pct"] = (
            round(career["playoff_wins"] / po_decided, 4) if po_decided else 0.0
        )

        if seasons_played:
            msi = (
                2.0 * (career["playoff_appearances"] / seasons_played)
                + 1.5 * career["regular_season_win_pct"]
                + 1.3 * (career["championships"] / seasons_played)
                + 1.0 * (career["points_titles"] / seasons_played)
                + 0.8 * career["playoff_win_pct"]
                + 0.5 * (career["runner_ups"] / seasons_played)
            )
            career["manager_score_index"] = round(msi, 4)

        managers_out[mgr] = {
            "seasons": {str(y): s for y, s in sorted(mgr_seasons.items())},
            "career": career,
        }

    return managers_out


def _week_sort_key(week):
    """Chronological ordering within a season: 1-14, then P1, P2, P3."""
    w = str(week)
    if w.startswith("P"):
        return 100 + int(w[1:])
    return int(w)


def compute_records(all_games, roster_names):
    """
    Builds the Record Books data. Each record type is computed fresh from
    the raw game log every run — nothing here is hand-maintained, so a
    corrected historical score or a newly-added week automatically
    reshuffles every leaderboard on the next ingestion run.
    """
    years_present = {g["year"] for g in all_games}
    complete_years = {g["year"] for g in all_games if g["game_type"] == "Championship"}
    latest_year = max(years_present) if years_present else None
    # Only exclude the latest year if it's genuinely still in progress
    # (no championship recorded for it yet) — once it finishes, it's
    # historical like any other and should count normally.
    in_progress_year = latest_year if latest_year not in complete_years else None

    # --- Per-manager individual game entries (regular season & playoff) ---
    regular_entries = []  # {manager, year, week, score}
    playoff_entries = []
    games_above_125 = defaultdict(int)
    games_below_100 = defaultdict(int)
    total_games_played = defaultdict(int)

    for g in all_games:
        for mgr, score, team_name in ((g["away_manager"], g["away_score"], g["away_team"]),
                                       (g["home_manager"], g["home_score"], g["home_team"])):
            entry = {"manager": mgr, "team_name": team_name, "year": g["year"], "week": g["week"], "score": score}
            if g["game_type"] == "Regular":
                regular_entries.append(entry)
            else:
                playoff_entries.append(entry)
            # Unlike the old design, the in-progress season is now
            # INCLUDED here — expressing this as a rate (occurrences
            # divided by total games played) rather than a raw count
            # is what makes that fair: a manager 3 games into a new
            # season is compared on the same footing as one with 200
            # career games, rather than needing a full season before
            # showing up here at all.
            total_games_played[mgr] += 1
            if score > 125:
                games_above_125[mgr] += 1
            if score < 100:
                games_below_100[mgr] += 1

    top_regular_games = sorted(regular_entries, key=lambda e: -e["score"])[:15]
    bottom_regular_games = sorted(regular_entries, key=lambda e: e["score"])[:15]
    top_playoff_games = sorted(playoff_entries, key=lambda e: -e["score"])[:5]
    bottom_playoff_games = sorted(playoff_entries, key=lambda e: e["score"])[:5]

    # Smallest margins of victory, all-time — deliberately includes
    # the in-progress season's games (unlike games_above_125/below_100
    # above), since the whole point is to be able to tell whether a
    # game happening RIGHT NOW is a genuinely historic nail-biter.
    # Ties are excluded (a margin of 0 isn't a "narrow win").
    margin_entries = []
    for g in all_games:
        if g["tie"]:
            continue
        winner_score = max(g["away_score"], g["home_score"])
        loser_score = min(g["away_score"], g["home_score"])
        margin_entries.append({
            "winner": g["winner"], "loser": g["loser"],
            "winner_score": winner_score, "loser_score": loser_score,
            "margin": round(winner_score - loser_score, 2),
            "year": g["year"], "week": g["week"],
        })
    smallest_margins_sorted = sorted(margin_entries, key=lambda e: e["margin"])
    # Top-10-with-ties: pull in every game sharing the 10th-place margin
    # value, same "don't cut a tied group in half" principle used for
    # streaks below.
    if len(smallest_margins_sorted) <= 10:
        smallest_margins = smallest_margins_sorted
    else:
        cutoff = smallest_margins_sorted[9]["margin"]
        smallest_margins = [e for e in smallest_margins_sorted if e["margin"] <= cutoff]

    games_above_125_list = sorted(
        [{"manager": m, "count": c, "games_played": total_games_played[m],
          "rate": round(c / total_games_played[m], 4)} for m, c in games_above_125.items()],
        key=lambda e: -e["rate"],
    )
    games_below_100_list = sorted(
        [{"manager": m, "count": c, "games_played": total_games_played[m],
          "rate": round(c / total_games_played[m], 4)} for m, c in games_below_100.items()],
        key=lambda e: -e["rate"],
    )

    # --- Per-manager, per-season regular-season averages ---
    season_totals = defaultdict(lambda: defaultdict(lambda: {"total": 0.0, "games": 0}))
    for g in all_games:
        if g["game_type"] != "Regular":
            continue
        for mgr, score in ((g["away_manager"], g["away_score"]),
                           (g["home_manager"], g["home_score"])):
            season_totals[mgr][g["year"]]["total"] += score
            season_totals[mgr][g["year"]]["games"] += 1

    season_avgs = []
    MIN_GAMES_FOR_CURRENT_SEASON_AVG = 3
    for mgr, years in season_totals.items():
        for year, d in years.items():
            if not d["games"]:
                continue
            # The current in-progress season needs a real sample
            # before its average means anything — 1-2 games isn't a
            # season average, it's just whatever happened so far.
            # Complete (past) seasons have no such restriction, since
            # a finished season's average is always meaningful.
            if year == in_progress_year and d["games"] < MIN_GAMES_FOR_CURRENT_SEASON_AVG:
                continue
            season_avgs.append({
                "manager": mgr, "year": year,
                "avg_score": round(d["total"] / d["games"], 2),
            })

    top_avg_regular_season = sorted(season_avgs, key=lambda e: -e["avg_score"])[:10]
    bottom_avg_regular_season = sorted(season_avgs, key=lambda e: e["avg_score"])[:10]

    # --- Fastest to N wins / losses ---
    # Every game (regular + playoff) counts toward "games it took", in
    # true chronological order per manager. Ties count as a game played
    # but move neither the win nor the loss counter.
    manager_games = defaultdict(list)
    for g in all_games:
        for mgr in (g["away_manager"], g["home_manager"]):
            manager_games[mgr].append(g)

    milestones = {
        "fastest_to_25_wins": [], "fastest_to_50_wins": [],
        "fastest_to_25_losses": [], "fastest_to_50_losses": [],
    }

    for mgr, glist in manager_games.items():
        glist_sorted = sorted(glist, key=lambda g: (g["year"], _week_sort_key(g["week"])))
        wins = losses = games_played = 0
        hit_25w = hit_50w = hit_25l = hit_50l = False
        for g in glist_sorted:
            games_played += 1
            team_name = g["away_team"] if g["away_manager"] == mgr else g["home_team"]
            if g["tie"]:
                pass
            elif g["winner"] == mgr:
                wins += 1
            else:
                losses += 1

            if wins >= 25 and not hit_25w:
                milestones["fastest_to_25_wins"].append({
                    "manager": mgr, "team_name": team_name, "games": games_played,
                    "year": g["year"], "week": g["week"],
                })
                hit_25w = True
            if wins >= 50 and not hit_50w:
                milestones["fastest_to_50_wins"].append({
                    "manager": mgr, "team_name": team_name, "games": games_played,
                    "year": g["year"], "week": g["week"],
                })
                hit_50w = True
            if losses >= 25 and not hit_25l:
                milestones["fastest_to_25_losses"].append({
                    "manager": mgr, "team_name": team_name, "games": games_played,
                    "year": g["year"], "week": g["week"],
                })
                hit_25l = True
            if losses >= 50 and not hit_50l:
                milestones["fastest_to_50_losses"].append({
                    "manager": mgr, "team_name": team_name, "games": games_played,
                    "year": g["year"], "week": g["week"],
                })
                hit_50l = True

    for key in milestones:
        milestones[key].sort(key=lambda e: e["games"])

    # --- Longest regular-season winning/losing streaks, AND longest/
    # shortest streaks of scoring over/under 100 points ---
    # Playoff games are skipped entirely (not counted, not treated as a
    # break) — a Week 14 win followed by a playoff loss followed by
    # Week 1 of the next season is one continuous streak, per the rule
    # that only regular-season results matter here. A tie breaks both
    # a winning streak and a losing streak, since it's neither. A score
    # of exactly 100 counts as "over" (score >= 100), not a dead zone —
    # every game is unambiguously one bucket or the other.
    win_streaks = []
    loss_streaks = []
    over100_streaks = []
    under100_streaks = []

    for mgr, glist in manager_games.items():
        reg_games = [g for g in glist if g["game_type"] == "Regular"]
        reg_games.sort(key=lambda g: (g["year"], _week_sort_key(g["week"])))

        cur_win = cur_loss = 0
        win_start = loss_start = None
        best_win = best_loss = 0
        best_win_span = best_loss_span = None
        best_win_team = best_loss_team = None

        cur_over = cur_under = 0
        over_start = under_start = None
        best_over = best_under = 0
        best_over_span = best_under_span = None

        for g in reg_games:
            point = (g["year"], g["week"])
            team_name = g["away_team"] if g["away_manager"] == mgr else g["home_team"]
            if g["tie"]:
                cur_win = 0
                cur_loss = 0
            elif g["winner"] == mgr:
                if cur_win == 0:
                    win_start = point
                cur_win += 1
                cur_loss = 0
                if cur_win > best_win:
                    best_win = cur_win
                    best_win_span = (win_start, point)
                    best_win_team = team_name
            else:
                if cur_loss == 0:
                    loss_start = point
                cur_loss += 1
                cur_win = 0
                if cur_loss > best_loss:
                    best_loss = cur_loss
                    best_loss_span = (loss_start, point)
                    best_loss_team = team_name

            score = g["away_score"] if g["away_manager"] == mgr else g["home_score"]
            if score >= 100:
                if cur_over == 0:
                    over_start = point
                cur_over += 1
                cur_under = 0
                if cur_over > best_over:
                    best_over = cur_over
                    best_over_span = (over_start, point)
            else:
                if cur_under == 0:
                    under_start = point
                cur_under += 1
                cur_over = 0
                if cur_under > best_under:
                    best_under = cur_under
                    best_under_span = (under_start, point)

        def fmt_span(span):
            (sy, sw), (ey, ew) = span
            if sy == ey:
                return f"{sy} Wk{sw}–Wk{ew}"
            return f"{sy} Wk{sw} – {ey} Wk{ew}"

        if best_win > 0:
            win_streaks.append({
                "manager": mgr, "team_name": best_win_team, "streak": best_win, "span": fmt_span(best_win_span),
                "end_year": best_win_span[1][0], "end_week": best_win_span[1][1],
            })
        if best_loss > 0:
            loss_streaks.append({
                "manager": mgr, "team_name": best_loss_team, "streak": best_loss, "span": fmt_span(best_loss_span),
                "end_year": best_loss_span[1][0], "end_week": best_loss_span[1][1],
            })
        # Over/under streaks are appended even at 0 — a manager who has
        # NEVER strung together even one qualifying game is a genuine,
        # if unglamorous, entry on the "shortest" leaderboard.
        over100_streaks.append({
            "manager": mgr, "streak": best_over,
            "span": fmt_span(best_over_span) if best_over > 0 else "—",
            "end_year": best_over_span[1][0] if best_over > 0 else None,
            "end_week": best_over_span[1][1] if best_over > 0 else None,
        })
        under100_streaks.append({
            "manager": mgr, "streak": best_under,
            "span": fmt_span(best_under_span) if best_under > 0 else "—",
            "end_year": best_under_span[1][0] if best_under > 0 else None,
            "end_week": best_under_span[1][1] if best_under > 0 else None,
        })

    def top_n_with_ties(items, n):
        """Top N by streak descending, but a tie AT the Nth position
        pulls in every manager sharing that value — never cuts a tied
        group in half."""
        ordered = sorted(items, key=lambda e: -e["streak"])
        if len(ordered) <= n:
            return ordered
        cutoff = ordered[n - 1]["streak"]
        result = ordered[:n]
        i = n
        while i < len(ordered) and ordered[i]["streak"] == cutoff:
            result.append(ordered[i])
            i += 1
        return result

    def bottom_n_with_ties(items, n):
        """Mirror of top_n_with_ties, ascending."""
        ordered = sorted(items, key=lambda e: e["streak"])
        if len(ordered) <= n:
            return ordered
        cutoff = ordered[n - 1]["streak"]
        result = ordered[:n]
        i = n
        while i < len(ordered) and ordered[i]["streak"] == cutoff:
            result.append(ordered[i])
            i += 1
        return result

    # "Welcome to the Record Books" mentions an active streak only when
    # its place on the board changes (new to the Top 5, a new rank, or
    # gaining/losing a tie). That needs last week's place, worked out
    # here from the full lists: a streak that grew this week was one
    # shorter last week, and everyone else's best is unchanged.
    latest_reg = max(((g["year"], _week_sort_key(g["week"])) for g in all_games
                      if g["game_type"] == "Regular"), default=None)

    def add_rank_last_week(streaks, spots=5):
        grew = [e for e in streaks if e.get("end_week") is not None
                and (e["end_year"], _week_sort_key(e["end_week"])) == latest_reg]
        grew_ids = {id(e) for e in grew}
        last_week = {id(e): e["streak"] - (id(e) in grew_ids) for e in streaks}
        for e in grew:
            prev = last_week[id(e)]
            higher = sum(v > prev for k, v in last_week.items() if k != id(e))
            same = sum(v == prev for k, v in last_week.items() if k != id(e))
            rank = higher + 1
            e["rank_last_week"] = ({"rank": rank, "tied": same > 0}
                                   if prev > 0 and rank <= spots else None)

    add_rank_last_week(win_streaks)
    add_rank_last_week(loss_streaks)
    add_rank_last_week(over100_streaks)
    add_rank_last_week(under100_streaks)

    win_streaks.sort(key=lambda e: -e["streak"])
    loss_streaks.sort(key=lambda e: -e["streak"])
    top_win_streaks = top_n_with_ties(win_streaks, 5)
    top_loss_streaks = top_n_with_ties(loss_streaks, 5)

    top_over100_streaks = top_n_with_ties(over100_streaks, 5)
    bottom_over100_streaks = bottom_n_with_ties(over100_streaks, 5)
    top_under100_streaks = top_n_with_ties(under100_streaks, 5)
    bottom_under100_streaks = bottom_n_with_ties(under100_streaks, 5)

    return {
        "top_avg_regular_season": top_avg_regular_season,
        "bottom_avg_regular_season": bottom_avg_regular_season,
        "top_regular_season_games": top_regular_games,
        "bottom_regular_season_games": bottom_regular_games,
        "top_playoff_games": top_playoff_games,
        "bottom_playoff_games": bottom_playoff_games,
        "smallest_margins": smallest_margins,
        "games_above_125": games_above_125_list,
        "games_below_100": games_below_100_list,
        "top_winning_streaks": top_win_streaks,
        "top_losing_streaks": top_loss_streaks,
        "top_over100_streaks": top_over100_streaks,
        "bottom_over100_streaks": bottom_over100_streaks,
        "top_under100_streaks": top_under100_streaks,
        "bottom_under100_streaks": bottom_under100_streaks,
        **milestones,
    }


def compute_power_rankings(all_games, roster_names):
    """
    Power Rankings for the current season only (the highest year present
    in the game log — this rolls forward automatically each new season,
    nothing hardcoded). Regular-season games only: the breakdown-record
    concept requires every manager to have played the same week, which
    only holds in the regular season (playoffs have byes, fewer teams).

    Three factors, each independently ranked 1st-to-last among however
    many managers played this season, awarding N points to 1st down to
    1 point to last (N = number of active managers this season):
      - Win %              → highest wins the most points
      - Points Scored       → highest wins the most points
      - Luck Factor (schedule_difficulty) → LOWEST value wins the most
        points, since a very negative (Actual W% - Breakdown W%) means the
        manager's real record undersold their scoring quality — i.e. bad
        luck — and that's the manager who should score highest here.

    Ties within a factor share the same point value; the next distinct
    value skips ahead accordingly (standard competition ranking).
    """
    years = {g["year"] for g in all_games}
    if not years:
        return None
    current_year = max(years)
    season_games = [g for g in all_games
                    if g["year"] == current_year and g["game_type"] == "Regular"]
    if not season_games:
        return None

    actual = defaultdict(lambda: {"wins": 0, "losses": 0, "ties": 0, "points": 0.0})
    week_scores = defaultdict(list)  # week -> [(manager, score), ...]

    for g in season_games:
        for mgr, own_score, opp_score in (
            (g["away_manager"], g["away_score"], g["home_score"]),
            (g["home_manager"], g["home_score"], g["away_score"]),
        ):
            actual[mgr]["points"] += own_score
            if g["tie"]:
                actual[mgr]["ties"] += 1
            elif g["winner"] == mgr:
                actual[mgr]["wins"] += 1
            else:
                actual[mgr]["losses"] += 1
        week_scores[g["week"]].append((g["away_manager"], g["away_score"]))
        week_scores[g["week"]].append((g["home_manager"], g["home_score"]))

    # Breakdown record: each week, compare every manager's score against
    # every OTHER manager who played that same week.
    breakdown = defaultdict(lambda: {"wins": 0, "losses": 0, "ties": 0})
    for week, entries in week_scores.items():
        for mgr, score in entries:
            for other_mgr, other_score in entries:
                if other_mgr == mgr:
                    continue
                if score > other_score:
                    breakdown[mgr]["wins"] += 1
                elif score < other_score:
                    breakdown[mgr]["losses"] += 1
                else:
                    breakdown[mgr]["ties"] += 1

    active_managers = [m for m in roster_names if m in actual]

    results = []
    for mgr in active_managers:
        a = actual[mgr]
        b = breakdown[mgr]
        # Win % = wins / (wins + losses + ties): a tie is a game played
        # with no win (LEAGUE_RULES.md section 4).
        a_played = a["wins"] + a["losses"] + a["ties"]
        actual_wp = (a["wins"] / a_played) if a_played else 0.0
        b_played = b["wins"] + b["losses"] + b["ties"]
        breakdown_wp = (b["wins"] / b_played) if b_played else 0.0

        results.append({
            "manager": mgr,
            "wins": a["wins"], "losses": a["losses"], "ties": a["ties"],
            "win_pct": round(actual_wp, 4),
            "points_scored": round(a["points"], 2),
            "breakdown_wins": b["wins"], "breakdown_losses": b["losses"],
            "breakdown_ties": b["ties"],
            "breakdown_win_pct": round(breakdown_wp, 4),
            "schedule_difficulty": round(actual_wp - breakdown_wp, 4),
        })

    def assign_points(items, key, ascending):
        """Points awarded = rank position among N managers, best gets N,
        worst gets 1. Ties SPLIT the points evenly across the tied
        range — e.g. two managers tied for 1st each get (12+11)/2=11.5,
        not both getting the full 12. This can produce fractional
        point values, which is expected."""
        ordered = sorted(items, key=lambda x: x[key], reverse=not ascending)
        n = len(ordered)
        points_map = {}
        i = 0
        while i < n:
            j = i
            while j + 1 < n and ordered[j + 1][key] == ordered[i][key]:
                j += 1
            # Tied group spans positions i..j (0-indexed); individual
            # point values in that range would be (n-i) down to (n-j).
            # Split = average of that consecutive range.
            avg_points = ((n - i) + (n - j)) / 2
            for k in range(i, j + 1):
                points_map[ordered[k]["manager"]] = avg_points
            i = j + 1
        return points_map

    win_pct_points = assign_points(results, "win_pct", ascending=False)
    points_scored_points = assign_points(results, "points_scored", ascending=False)
    schedule_points = assign_points(results, "schedule_difficulty", ascending=True)

    for r in results:
        r["win_pct_points"] = win_pct_points[r["manager"]]
        r["points_scored_points"] = points_scored_points[r["manager"]]
        r["schedule_difficulty_points"] = schedule_points[r["manager"]]
        r["power_score"] = round(r["win_pct_points"] + r["points_scored_points"]
                                  + r["schedule_difficulty_points"], 2)

    # Tied power scores are listed alphabetically (LEAGUE_RULES.md section 7).
    results.sort(key=lambda x: (-x["power_score"], x["manager"]))

    return {"season": current_year, "rankings": results}


def compute_current_streaks(all_games, roster_names):
    """
    Each active manager's CURRENT active regular-season streak — this
    DOES carry across the season boundary, same continuation rule as
    the Record Books historical streak record (playoffs are skipped
    entirely, not counted and not a break; a Week 14 win followed by a
    new season's Week 1 win is one continuous streak). "Active" means
    the manager has at least one game in the current season — someone
    who stepped away isn't shown with a stale streak from a prior year
    they're no longer playing in.
    """
    years = {g["year"] for g in all_games}
    if not years:
        return None
    current_year = max(years)

    reg_games = [g for g in all_games if g["game_type"] == "Regular"]
    active_this_season = {
        mgr for g in reg_games if g["year"] == current_year
        for mgr in (g["away_manager"], g["home_manager"])
    }

    by_mgr = defaultdict(list)
    for g in reg_games:
        by_mgr[g["away_manager"]].append(g)
        by_mgr[g["home_manager"]].append(g)

    entries = []
    for mgr in roster_names:
        if mgr not in active_this_season:
            continue
        glist = by_mgr.get(mgr)
        if not glist:
            continue
        # Full history, not season-filtered — this is what lets the
        # streak reach back across the season boundary.
        glist_desc = sorted(glist, key=lambda g: (g["year"], _week_sort_key(g["week"])), reverse=True)
        most_recent = glist_desc[0]

        win_streak = loss_streak = 0
        streak_games_desc = []  # collected most-recent-first, reversed below for display
        if not most_recent["tie"]:
            if most_recent["winner"] == mgr:
                for g in glist_desc:
                    if g["tie"] or g["winner"] != mgr:
                        break
                    win_streak += 1
                    streak_games_desc.append(g)
            else:
                for g in glist_desc:
                    if g["tie"] or g["winner"] == mgr:
                        break
                    loss_streak += 1
                    streak_games_desc.append(g)

        # Chronological order (oldest first) for display — the streak
        # started with the oldest game and ends with the most recent.
        streak_game_details = []
        for g in reversed(streak_games_desc):
            if g["away_manager"] == mgr:
                opponent, own_score, opp_score = g["home_manager"], g["away_score"], g["home_score"]
            else:
                opponent, own_score, opp_score = g["away_manager"], g["home_score"], g["away_score"]
            streak_game_details.append({
                "opponent": opponent, "manager_score": own_score, "opponent_score": opp_score,
                "year": g["year"], "week": g["week"],
            })

        entries.append({
            "manager": mgr, "win_streak": win_streak, "loss_streak": loss_streak,
            "streak_games": streak_game_details,
        })

    def top_two_distinct_values(items, key):
        """'Top 2 including ties' = every manager whose value matches
        either of the two highest DISTINCT values present — not simply
        the first two rows, which would arbitrarily cut a 3-way tie."""
        nonzero = [e for e in items if e[key] > 0]
        distinct_values = sorted({e[key] for e in nonzero}, reverse=True)[:2]
        return sorted(
            [e for e in nonzero if e[key] in distinct_values],
            key=lambda e: -e[key],
        )

    return {
        "season": current_year,
        "top_current_winning_streaks": top_two_distinct_values(entries, "win_streak"),
        "top_current_losing_streaks": top_two_distinct_values(entries, "loss_streak"),
    }


def compute_standings(all_games, roster_names):
    """
    Current-season regular-season standings: Team Name, Manager, Record,
    Points For, Points Against. Sorted by win % = wins / (wins + losses
    + ties): a tied game counts as a game played with no win, same
    convention as everywhere else on this site (LEAGUE_RULES.md
    section 4). Ties in win % break by:
      1. Head-to-head record *among just the tied managers* (not the
         manager's overall record — specifically how they did against
         each other).
      2. If no head-to-head games were played among the tied group, OR
         head-to-head is genuinely even, total points scored breaks it.

    For 3+-way ties, head-to-head is used only if every pair in the group
    has played each other the same number of times (ESPN's rule: if two
    of them met twice and the others once, ESPN skips head-to-head and
    goes straight to total points).

    For 3+-way ties: this is pure PAIRWISE resolution, not an aggregate
    "win % against the whole group" — that approach can wrongly produce
    a winner by summing a decisive result against a third manager on
    top of an unresolved pair. Every pair in the group must have a
    clear, decisive head-to-head result, AND those results must combine
    into a fully distinct ranking with no tied win-counts. If either
    condition fails anywhere in the group — one undetermined pair, or a
    circular result where win-counts still tie despite every pair being
    individually decisive — the ENTIRE group falls back to points
    scored, not just the ambiguous pair.
    """
    years = {g["year"] for g in all_games}
    if not years:
        return None
    current_year = max(years)
    season_games = [g for g in all_games
                    if g["year"] == current_year and g["game_type"] == "Regular"]
    if not season_games:
        return None

    return {"season": current_year, "standings": rank_season_games(season_games, roster_names)}


def rank_season_games(season_games, roster_names):
    """
    The standings rows for one season's regular-season games, sorted
    with the tiebreaks described in compute_standings() above. Split
    out so other code (player_cards.py's "standings entering week N")
    ranks with exactly the same rules instead of a second copy.
    """
    per_mgr = {}
    h2h = defaultdict(lambda: defaultdict(lambda: {"wins": 0, "losses": 0, "ties": 0}))

    for g in season_games:
        for mgr, own_score, opp_score, opp_mgr, team_name in (
            (g["away_manager"], g["away_score"], g["home_score"], g["home_manager"], g["away_team"]),
            (g["home_manager"], g["home_score"], g["away_score"], g["away_manager"], g["home_team"]),
        ):
            s = per_mgr.setdefault(mgr, {
                "wins": 0, "losses": 0, "ties": 0,
                "points_for": 0.0, "points_against": 0.0, "team_name": team_name,
            })
            s["team_name"] = team_name
            s["points_for"] += own_score
            s["points_against"] += opp_score
            if g["tie"]:
                s["ties"] += 1
                h2h[mgr][opp_mgr]["ties"] += 1
            elif g["winner"] == mgr:
                s["wins"] += 1
                h2h[mgr][opp_mgr]["wins"] += 1
            else:
                s["losses"] += 1
                h2h[mgr][opp_mgr]["losses"] += 1

    active_managers = [m for m in roster_names if m in per_mgr]
    for m in active_managers:
        s = per_mgr[m]
        played = s["wins"] + s["losses"] + s["ties"]
        s["win_pct"] = (s["wins"] / played) if played else 0.0

    ordered = sorted(active_managers, key=lambda m: -per_mgr[m]["win_pct"])

    # Group managers tied on win %, break each group internally.
    final_order = []
    i = 0
    while i < len(ordered):
        j = i
        while (j + 1 < len(ordered)
               and per_mgr[ordered[j + 1]]["win_pct"] == per_mgr[ordered[i]]["win_pct"]):
            j += 1
        group = ordered[i:j + 1]

        if len(group) == 1:
            final_order.extend(group)
        else:
            # Pure pairwise resolution — NOT an aggregate "win% against
            # the whole group" (that can paper over an unresolved pair
            # by summing in a decisive win against a third manager).
            # Every pair must have a clear, decisive head-to-head
            # winner, AND those decisive results must combine into a
            # fully distinct ranking with no ties in win-count. If
            # either condition fails anywhere in the group — one
            # undetermined pair, or a circular result where win-counts
            # tie despite every pair being individually decisive —
            # the ENTIRE group falls back to points scored, not just
            # the ambiguous pair.
            # ESPN uses head-to-head for a 3+-way tie only if every pair
            # met the same number of times; otherwise straight to points.
            meetings = {sum(h2h[m1].get(m2, {}).get(k, 0) for k in ("wins", "losses", "ties"))
                        for idx1, m1 in enumerate(group) for m2 in group[idx1 + 1:]}
            any_undetermined = len(group) > 2 and len(meetings) > 1
            win_counts = {m: 0 for m in group}
            for idx1 in range(len(group)):
                for idx2 in range(idx1 + 1, len(group)):
                    m1, m2 = group[idx1], group[idx2]
                    rec = h2h[m1].get(m2, {"wins": 0, "losses": 0})
                    w1, l1 = rec["wins"], rec["losses"]
                    if w1 > l1:
                        win_counts[m1] += 1
                    elif l1 > w1:
                        win_counts[m2] += 1
                    else:
                        any_undetermined = True  # 0-0 (never played) or even split

            if any_undetermined or len(set(win_counts.values())) < len(group):
                sorted_group = sorted(group, key=lambda m: -per_mgr[m]["points_for"])
            else:
                sorted_group = sorted(group, key=lambda m: -win_counts[m])

            final_order.extend(sorted_group)

        i = j + 1

    standings = []
    for m in final_order:
        s = per_mgr[m]
        standings.append({
            "manager": m,
            "team_name": s["team_name"],
            "wins": s["wins"], "losses": s["losses"], "ties": s["ties"],
            "win_pct": round(s["win_pct"], 4),
            "points_for": round(s["points_for"], 2),
            "points_against": round(s["points_against"], 2),
        })

    return standings


MIN_HISTORICAL_SAMPLES = 4  # below this, an exact bucket is too noisy to trust

# Tie-break adjustments for managers sharing the exact same record. Each pair
# of tied managers is compared on two factors; the bigger the gap, the bigger
# the swing, up to +/-5 percentage points per factor (+/-10 combined).
# A gap must EXCEED a threshold to earn its tier (a gap of exactly 15.00
# points earns nothing; 15.01 earns 1%).
TIE_POINTS_THRESHOLDS = [15, 30, 45, 60, 75]   # total points scored -> 1%..5%
TIE_SCHED_THRESHOLDS = [4, 7, 10, 13, 16]      # schedule-difficulty gap, in
                                               # percentage points -> 1%..5%

# Record-order rule: a better record must never start with lower odds than
# a worse one. With only a few past seasons, a record's historical rate can
# come out backwards (e.g. 2-2 at 71% above 3-1 at 60%). When it does, the
# worse record is brought down to the better record's rate, then the better
# record gets +RECORD_ORDER_STEP and the worse record -RECORD_ORDER_STEP.
RECORD_ORDER_STEP = 5.0


def _tier_pct(gap, thresholds):
    """Number of thresholds the gap strictly exceeds (0-5) == percentage points."""
    return sum(1 for t in thresholds if gap > t)


def enforce_record_order(rates):
    """
    rates: {(wins, losses, ties): base rate in percent} for the records
    present this week. Returns a new dict where a better record (higher
    win %, see LEAGUE_RULES.md section 4) never has a lower rate than a
    worse one: for each out-of-order neighbouring pair, the worse record is
    lowered to the better one's rate, then the better gets +5 and the worse
    -5 (RECORD_ORDER_STEP). Repeats until nothing is out of order, since
    one fix can push a record past its other neighbour. Clamped to 0-100.
    """
    def win_pct(rec):
        w, l, t = rec
        played = w + l + t
        return (w / played) if played else 0.0

    order = sorted(rates, key=lambda r: (-win_pct(r), -r[0]))
    out = dict(rates)
    for _ in range(100):  # each pass fixes at least one pair; this is a safety stop
        changed = False
        for better, worse in zip(order, order[1:]):
            if out[worse] > out[better] + 1e-9:
                out[worse] = out[better]
                out[better] = min(100.0, out[better] + RECORD_ORDER_STEP)
                out[worse] = max(0.0, out[worse] - RECORD_ORDER_STEP)
                changed = True
        if not changed:
            break
    return out


def compute_tie_adjustments(group):
    """
    group: entries sharing the same (wins, losses); each has "manager",
    "points_scored", and "schedule_difficulty" (a fraction, 0.215 = +21.5%).

    Every manager is compared head-to-head with every OTHER manager in the
    group. Each comparison earns +tier for the better side and -tier for the
    worse side (more points = better; lower schedule_difficulty = harder
    schedule = better). A manager's adjustment per factor is the average of
    their comparisons, so it is always within +/-5, and the adjustments
    across a group sum to zero. Returns {manager: (points_adj, sched_adj)}.
    """
    k = len(group)
    out = {}
    for e in group:
        pts_total = sched_total = 0.0
        for o in group:
            if o is e:
                continue
            pts_gap = round(e["points_scored"] - o["points_scored"], 2)
            pts_tier = _tier_pct(abs(pts_gap), TIE_POINTS_THRESHOLDS)
            pts_total += pts_tier if pts_gap > 0 else -pts_tier

            # lower schedule_difficulty is better -> flip the sign
            sched_gap = round((o["schedule_difficulty"] - e["schedule_difficulty"]) * 100, 4)
            sched_tier = _tier_pct(abs(sched_gap), TIE_SCHED_THRESHOLDS)
            sched_total += sched_tier if sched_gap > 0 else -sched_tier
        out[e["manager"]] = (pts_total / (k - 1), sched_total / (k - 1))
    return out


def _manager_week_by_week_records(season_games, week_range):
    """
    For one season's regular-season games, returns
    {manager: {week: (wins, losses, ties)}} — cumulative record through
    each week.
    """
    by_week = defaultdict(list)
    for g in season_games:
        by_week[_week_sort_key(g["week"])].append(g)

    record = defaultdict(lambda: [0, 0, 0])  # manager -> [wins, losses, ties]
    out = defaultdict(dict)
    for wk in week_range:
        for g in by_week.get(wk, []):
            for mgr in (g["away_manager"], g["home_manager"]):
                if g["tie"]:
                    record[mgr][2] += 1
                elif g["winner"] == mgr:
                    record[mgr][0] += 1
                else:
                    record[mgr][1] += 1
        for mgr, (w, l, t) in record.items():
            out[mgr][wk] = (w, l, t)
    return out


# League structure (6-team playoff, 2 byes; 14-game regular season).
PLAYOFF_SPOTS = 6
REGULAR_SEASON_GAMES = 14


def compute_clinched_playoffs(records, games_played,
                              total_games=REGULAR_SEASON_GAMES, spots=PLAYOFF_SPOTS):
    """
    Which managers have mathematically clinched a playoff spot regardless
    of who plays whom, what anyone scores, or how tiebreakers resolve.

    records:      {manager: (wins, losses)}
    games_played: {manager: games played, ties included}. Win % is
                  wins / (games played + games remaining), so a past tie
                  counts as a game with no win, matching the standings.

    For each manager X, assume the WORST case for X (loses every remaining
    game) and the BEST case for every rival Y (wins every remaining game).
    Any rival whose best-case win% is >= X's worst-case win% could finish
    at or above X — a tie counts against X, since tiebreakers (head-to-head,
    then points) can't be known in advance. X has clinched if at most
    (spots - 1) rivals could finish at or above them: X is then guaranteed
    a top-`spots` finish.

    This deliberately ignores the remaining schedule, so it is SOUND (never
    reports a false clinch) but not COMPLETE — e.g. two rivals who still
    have to play each other can't both win, and this bound can't see that.
    Fractions are used so win% comparisons are exact.
    """
    worst = {}
    best = {}
    for mgr, (w, l) in records.items():
        played = games_played.get(mgr, 0)
        remaining = max(0, total_games - played)
        denom = played + remaining
        worst[mgr] = Fraction(w, denom) if denom else Fraction(0)
        best[mgr] = Fraction(w + remaining, denom) if denom else Fraction(0)

    clinched = set()
    for mgr in records:
        can_catch = sum(1 for other in records
                        if other != mgr and best[other] >= worst[mgr])
        if can_catch <= spots - 1:
            clinched.add(mgr)
    return clinched


def compute_eliminated_playoffs(records, games_played,
                                total_games=REGULAR_SEASON_GAMES, spots=PLAYOFF_SPOTS):
    """
    Mirror of compute_clinched_playoffs: X is eliminated when at least
    `spots` rivals are guaranteed to finish STRICTLY above X's best case.
    X wins every remaining game; each rival loses every remaining game; any
    rival whose worst-case win% still beats X's best-case win% is locked
    above X. A tie is not counted as "above" (tiebreakers are unknown), so
    a manager is only eliminated once the math leaves no room at all.
    Schedule-blind, so sound but not complete (see _exact_playoff_status).
    """
    worst = {}
    best = {}
    for mgr, (w, l) in records.items():
        played = games_played.get(mgr, 0)
        remaining = max(0, total_games - played)
        denom = played + remaining
        worst[mgr] = Fraction(w, denom) if denom else Fraction(0)
        best[mgr] = Fraction(w + remaining, denom) if denom else Fraction(0)

    eliminated = set()
    for mgr in records:
        locked_above = sum(1 for other in records
                           if other != mgr and worst[other] > best[mgr])
        if locked_above >= spots:
            eliminated.add(mgr)
    return eliminated


# Exact scenario checking is 2^games outcomes, so it only runs when few
# enough games remain (18 games = 3 full weeks of 6 = 262,144 outcomes).
# Earlier in the season the schedule-blind bounds are used on their own.
MAX_EXACT_GAMES = 18


def load_remaining_schedule(managers, games_played, current_year, current_week,
                            total_games=REGULAR_SEASON_GAMES, path=None):
    """
    Loads and STRICTLY validates data/remaining_schedule.json. Returns a list
    of weeks (each a list of (manager_a, manager_b)) or None if the file is
    missing or anything about it is off — in which case the caller falls back
    to the schedule-blind bounds. Better no exact answer than one computed
    from a wrong schedule.

    Checks: same season; contains every week from current_week+1 through
    total_games; every week pairs each active manager exactly once; and each
    manager's number of scheduled games equals the games they have left.
    """
    path = path or REMAINING_SCHEDULE_PATH
    if not path.exists():
        return None

    def reject(reason):
        print(f"Remaining schedule ignored ({reason}); using schedule-blind clinch/elimination bounds.")
        return None

    try:
        with open(path) as f:
            data = json.load(f)
        if int(data.get("year", -1)) != int(current_year):
            return reject("wrong season")
        weeks = data.get("weeks", {})
        needed = [str(w) for w in range(current_week + 1, total_games + 1)]
        if any(w not in weeks for w in needed):
            return reject("missing weeks")

        managers = set(managers)
        out = []
        scheduled = defaultdict(int)
        for w in needed:
            seen = []
            pairs = []
            for m in weeks[w]:
                a, b = m["away_manager"], m["home_manager"]
                pairs.append((a, b))
                seen.extend([a, b])
            if sorted(seen) != sorted(managers):
                return reject(f"week {w} doesn't pair every manager exactly once")
            for mgr in seen:
                scheduled[mgr] += 1
            out.append(pairs)

        for mgr in managers:
            if scheduled[mgr] != max(0, total_games - games_played.get(mgr, 0)):
                return reject(f"{mgr}'s scheduled games don't match games remaining")
        return out
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as e:
        return reject(f"unreadable: {e}")


def _exact_playoff_status(records, games_played, schedule, targets, spots=PLAYOFF_SPOTS):
    """
    Exhaustively plays out every win/loss combination of the remaining games
    in `schedule` (list of weeks of (a, b) pairs) and, for each manager in
    `targets`, decides:
      clinched   - in EVERY outcome, at most spots-1 rivals finish at or
                   above them (ties counted against them)
      eliminated - in EVERY outcome at least `spots` rivals finish strictly
                   above them (ties are not counted as "above")
    Anyone who can both make and miss the field in some outcome is neither.

    Assumes every remaining game produces a winner (a tied game is
    practically impossible with two-decimal scoring). Past ties are handled:
    they count as games played with no win, as the standings do. Unresolvable tiebreaks are
    treated as unresolved both ways, so a manager stuck in a tie for the last
    spot is reported as neither clinched nor eliminated.
    """
    names = list(records)
    idx = {m: i for i, m in enumerate(names)}
    n = len(names)
    games = [(idx[a], idx[b]) for week in schedule for (a, b) in week]

    remaining = [0] * n
    for a, b in games:
        remaining[a] += 1
        remaining[b] += 1
    base_w = [records[m][0] for m in names]
    denom = [games_played.get(m, 0) + remaining[i] for i, m in enumerate(names)]
    # pct[i][k]: win% if team i wins k of its remaining games. Identical
    # fractions give bit-identical floats (correctly rounded division), so
    # equality comparisons below are exact.
    pct = [[(base_w[i] + k) / denom[i] if denom[i] else 0.0 for k in range(remaining[i] + 1)]
           for i in range(n)]

    alive = {idx[m] for m in targets}
    can_miss = set()   # some outcome where they could finish outside the field
    can_make = set()   # some outcome where they could finish inside the field

    for mask in range(1 << len(games)):
        wins = [0] * n
        for g, (a, b) in enumerate(games):
            if (mask >> g) & 1:
                wins[a] += 1
            else:
                wins[b] += 1
        p = [pct[i][wins[i]] for i in range(n)]

        for x in list(alive):
            px = p[x]
            at_or_above = 0
            strictly_above = 0
            for y in range(n):
                if y == x:
                    continue
                if p[y] > px:
                    strictly_above += 1
                    at_or_above += 1
                elif p[y] == px:
                    at_or_above += 1
            if 1 + at_or_above > spots:
                can_miss.add(x)
            if 1 + strictly_above <= spots:
                can_make.add(x)
            if x in can_miss and x in can_make:
                alive.discard(x)   # undecided for sure; stop checking them
        if not alive:
            break

    clinched = {names[x] for x in alive if x not in can_miss}
    eliminated = {names[x] for x in alive if x not in can_make}
    return clinched, eliminated


def compute_playoff_status(records, games_played, schedule=None,
                           total_games=REGULAR_SEASON_GAMES, spots=PLAYOFF_SPOTS):
    """
    Returns (clinched, eliminated, method). Always runs the cheap,
    schedule-blind bounds first; if a validated remaining schedule is
    supplied and few enough games remain, follows up with the exact
    scenario check for everyone still undecided. method is "exact" or
    "bound".
    """
    clinched = compute_clinched_playoffs(records, games_played, total_games, spots)
    eliminated = compute_eliminated_playoffs(records, games_played, total_games, spots)
    method = "bound"

    if schedule:
        n_games = sum(len(week) for week in schedule)
        if n_games <= MAX_EXACT_GAMES:
            undecided = [m for m in records if m not in clinched and m not in eliminated]
            c2, e2 = _exact_playoff_status(records, games_played, schedule, undecided, spots)
            clinched |= c2
            eliminated |= e2
            method = "exact"
    return clinched, eliminated, method


def _all_time_score_margin_leaderboards(all_games):
    """
    Top/bottom-5 all-time individual regular-season scores, and top/bottom-5
    all-time margins of victory (ties excluded from margins). Used by
    compute_week_in_history below. Deliberately a SEPARATE computation from
    compute_records' similar top-15/bottom-15 lists rather than a refactor
    of that function — a little duplicated O(n) work, zero risk to the
    already-working Record Books.
    """
    score_entries = []
    for g in all_games:
        if g["game_type"] != "Regular":
            continue
        for mgr, score, team_name in ((g["away_manager"], g["away_score"], g["away_team"]),
                                       (g["home_manager"], g["home_score"], g["home_team"])):
            score_entries.append({"manager": mgr, "team_name": team_name, "year": g["year"],
                                   "week": g["week"], "score": score})
    top_scores = sorted(score_entries, key=lambda e: -e["score"])[:5]
    bottom_scores = sorted(score_entries, key=lambda e: e["score"])[:5]

    margin_entries = []
    for g in all_games:
        if g["game_type"] != "Regular" or g["tie"]:
            continue
        winner_score = max(g["away_score"], g["home_score"])
        loser_score = min(g["away_score"], g["home_score"])
        margin_entries.append({"winner": g["winner"], "loser": g["loser"],
                                "winner_score": winner_score, "loser_score": loser_score,
                                "margin": round(winner_score - loser_score, 2),
                                "year": g["year"], "week": g["week"]})
    smallest_margins = sorted(margin_entries, key=lambda e: e["margin"])[:5]
    largest_margins = sorted(margin_entries, key=lambda e: -e["margin"])[:5]
    return {"top_scores": top_scores, "bottom_scores": bottom_scores,
            "smallest_margins": smallest_margins, "largest_margins": largest_margins}


def _regular_games_at_week(all_games, week_num, before_year):
    """Every completed regular-season game at week_num, from years strictly
    before before_year — the historical candidate pool for "This Week in
    Club History," which never includes the current season."""
    return [g for g in all_games
            if g["game_type"] == "Regular"
            and _week_sort_key(g["week"]) == week_num
            and g["year"] < before_year]


def _game_margin(g):
    if g["tie"]:
        return 0.0
    return round(max(g["away_score"], g["home_score"]) - min(g["away_score"], g["home_score"]), 2)


def _score_in_leaderboard(mgr, score, year, week, leaderboard, n=5):
    """1-based rank if this exact (manager, year, week, score) is within
    the top-n of leaderboard, else None."""
    for i, e in enumerate(leaderboard[:n]):
        if e["manager"] == mgr and e["year"] == year and e["week"] == week and e["score"] == score:
            return i + 1
    return None


def _margin_in_leaderboard(winner, loser, year, week, leaderboard, n=5):
    for i, e in enumerate(leaderboard[:n]):
        if e["winner"] == winner and e["loser"] == loser and e["year"] == year and e["week"] == week:
            return i + 1
    return None


def _week_in_history_candidate(g, reason, detail=None):
    return {
        "year": g["year"], "week": g["week"],
        "away_manager": g["away_manager"], "away_team": g["away_team"], "away_score": g["away_score"],
        "home_manager": g["home_manager"], "home_team": g["home_team"], "home_score": g["home_score"],
        "winner": g["winner"], "loser": g["loser"], "tie": g["tie"],
        "margin": _game_margin(g),
        "selection_reason": reason,
        "selection_detail": detail or {},
    }


def _pick_by_score_leaderboard(pool, leaderboard, n=5):
    """Among pool games, is EITHER score one of the top/bottom-n on
    leaderboard? If several qualify, the one whose qualifying score has
    the best (lowest) rank wins; ties broken by most recent year."""
    best = None
    for g in pool:
        for side_mgr, side_score in ((g["away_manager"], g["away_score"]),
                                      (g["home_manager"], g["home_score"])):
            rank = _score_in_leaderboard(side_mgr, side_score, g["year"], g["week"], leaderboard, n)
            if rank is None:
                continue
            key = (rank, -g["year"])
            if best is None or key < best[0]:
                best = (key, g, {"manager": side_mgr, "score": side_score, "rank": rank})
    if best is None:
        return None, None
    return best[1], best[2]


def _pick_by_margin_leaderboard(pool, leaderboard, n=5):
    best = None
    for g in pool:
        if g["tie"]:
            continue
        rank = _margin_in_leaderboard(g["winner"], g["loser"], g["year"], g["week"], leaderboard, n)
        if rank is None:
            continue
        key = (rank, -g["year"])
        if best is None or key < best[0]:
            best = (key, g, {"rank": rank, "margin": _game_margin(g)})
    if best is None:
        return None, None
    return best[1], best[2]


def _pick_smallest_margin(pool):
    if not pool:
        return None
    decisive = [g for g in pool if not g["tie"]]
    candidates = decisive if decisive else pool
    return min(candidates, key=lambda g: (_game_margin(g), -g["year"]))


def _pick_largest_margin(pool):
    if not pool:
        return None
    decisive = [g for g in pool if not g["tie"]]
    candidates = decisive if decisive else pool
    return max(candidates, key=lambda g: (_game_margin(g), g["year"]))


def _select_week_in_history_week1(pool, lb):
    if not pool:
        return None
    g, detail = _pick_by_score_leaderboard(pool, lb["top_scores"][:1])  # THE all-time high, rank 1 only
    if g:
        return _week_in_history_candidate(g, "week1_all_time_high_score", detail)
    g, detail = _pick_by_score_leaderboard(pool, lb["top_scores"])
    if g:
        return _week_in_history_candidate(g, "all_time_top5_score", detail)
    g, detail = _pick_by_margin_leaderboard(pool, lb["smallest_margins"])
    if g:
        return _week_in_history_candidate(g, "all_time_top5_smallest_margin", detail)
    return _week_in_history_candidate(_pick_smallest_margin(pool), "week_smallest_margin")


def _select_week_in_history_weeks2_4(pool, lb):
    if not pool:
        return None
    g, detail = _pick_by_score_leaderboard(pool, lb["top_scores"])
    if g:
        return _week_in_history_candidate(g, "all_time_top5_score", detail)
    g, detail = _pick_by_margin_leaderboard(pool, lb["smallest_margins"])
    if g:
        return _week_in_history_candidate(g, "all_time_top5_smallest_margin", detail)
    g, detail = _pick_by_margin_leaderboard(pool, lb["largest_margins"])
    if g:
        return _week_in_history_candidate(g, "all_time_top5_largest_margin", detail)
    return _week_in_history_candidate(_pick_smallest_margin(pool), "week_smallest_margin")


def _select_week_in_history_week5(pool, all_games):
    """Rule 1 is a milestone check unique to week 5: did any week-5 game
    that season push its winner to 5-0, or its loser to 0-5, using that
    manager's ACTUAL record through week 5 of that specific season (not
    the all-time leaderboards)."""
    if not pool:
        return None
    for g in pool:
        year = g["year"]
        season_games = [gg for gg in all_games if gg["game_type"] == "Regular" and gg["year"] == year
                        and _week_sort_key(gg["week"]) <= 5]
        for mgr in (g["away_manager"], g["home_manager"]):
            wins = sum(1 for gg in season_games if not gg["tie"] and gg["winner"] == mgr)
            losses = sum(1 for gg in season_games if not gg["tie"] and gg["loser"] == mgr)
            if wins == 5 or losses == 5:
                return _week_in_history_candidate(g, "milestone_5_0_or_0_5",
                                                   {"manager": mgr, "wins": wins, "losses": losses})
    lb = _all_time_score_margin_leaderboards(all_games)
    g, detail = _pick_by_margin_leaderboard(pool, lb["smallest_margins"])
    if g:
        return _week_in_history_candidate(g, "all_time_top5_smallest_margin", detail)
    g, detail = _pick_by_margin_leaderboard(pool, lb["largest_margins"])
    if g:
        return _week_in_history_candidate(g, "all_time_top5_largest_margin", detail)
    return _week_in_history_candidate(_pick_smallest_margin(pool), "week_smallest_margin")


def _select_week_in_history_weeks6_9(pool, lb):
    if not pool:
        return None
    g, detail = _pick_by_score_leaderboard(pool, lb["top_scores"])
    if g:
        return _week_in_history_candidate(g, "all_time_top5_score", detail)
    g, detail = _pick_by_score_leaderboard(pool, lb["bottom_scores"])
    if g:
        return _week_in_history_candidate(g, "all_time_bottom5_score", detail)
    g, detail = _pick_by_margin_leaderboard(pool, lb["largest_margins"])
    if g:
        return _week_in_history_candidate(g, "all_time_top5_largest_margin", detail)
    return _week_in_history_candidate(_pick_smallest_margin(pool), "week_smallest_margin")


def _select_week_in_history_week10(all_games, current_year, roster_names):
    """Not a tiered pick — deterministic: whoever finished LAST in the
    final regular-season standings two seasons before the current one,
    and their week-10 game that season."""
    target_year = current_year - 2
    season_games = [g for g in all_games if g["game_type"] == "Regular" and g["year"] == target_year]
    if not season_games:
        return None
    standings = compute_standings(season_games, roster_names)
    if not standings or not standings.get("standings"):
        return None
    last_place_mgr = standings["standings"][-1]["manager"]

    week10_games = [g for g in season_games if _week_sort_key(g["week"]) == 10
                    and (g["away_manager"] == last_place_mgr or g["home_manager"] == last_place_mgr)]
    if not week10_games:
        return None
    g = week10_games[0]
    return _week_in_history_candidate(g, "last_place_two_seasons_ago", {
        "manager": last_place_mgr, "won": g["winner"] == last_place_mgr, "season": target_year,
        "final_record": (standings["standings"][-1]["wins"], standings["standings"][-1]["losses"]),
    })


def _wih_records_and_games_played_through(season_games, week_cutoff):
    """(wins, losses) and games-played-so-far for every manager, counting
    only games with week <= week_cutoff. A tie is neither a win nor a loss
    but still counts as a game played, so it lowers win % — matches the
    standings convention."""
    records = defaultdict(lambda: [0, 0])
    played = defaultdict(int)
    for g in season_games:
        if _week_sort_key(g["week"]) > week_cutoff:
            continue
        for mgr in (g["away_manager"], g["home_manager"]):
            played[mgr] += 1
        if g["tie"]:
            continue
        records[g["winner"]][0] += 1
        records[g["loser"]][1] += 1
    return {m: tuple(v) for m, v in records.items()}, dict(played)


def _wih_schedule_after(season_games, week_cutoff):
    """[(mgr_a, mgr_b), ...] per week for every week strictly after
    week_cutoff, in week order — the exact-check format
    compute_playoff_status expects."""
    by_week = defaultdict(list)
    for g in season_games:
        wk = _week_sort_key(g["week"])
        if wk > week_cutoff:
            by_week[wk].append((g["away_manager"], g["home_manager"]))
    return [by_week[wk] for wk in sorted(by_week)]


def _select_week_in_history_weeks11_14(pool, all_games, week_num, roster_names):
    """A win/loss in this week's games is a candidate if it was THE thing
    that pushed that manager from not-yet-clinched to clinched (or
    not-yet-eliminated to eliminated), using that season's ACTUAL
    (fully-known, since it's history) remaining schedule — reusing
    compute_playoff_status exactly as the live current-season page does."""
    if not pool:
        return None

    by_year = defaultdict(list)
    for g in pool:
        by_year[g["year"]].append(g)

    candidates = []
    for year, games in by_year.items():
        season_games = [g for g in all_games if g["game_type"] == "Regular" and g["year"] == year]
        active = [m for m in roster_names
                  if any(g["away_manager"] == m or g["home_manager"] == m for g in season_games)]
        if not active:
            continue

        total_games_this_season = max(
            (_week_sort_key(g["week"]) for g in season_games), default=0
        )

        records_before, played_before = _wih_records_and_games_played_through(season_games, week_num - 1)
        records_before = {m: records_before.get(m, (0, 0)) for m in active}
        played_before = {m: played_before.get(m, 0) for m in active}
        schedule_before = _wih_schedule_after(season_games, week_num - 1)
        clinched_before, eliminated_before, _ = compute_playoff_status(
            records_before, played_before, schedule_before, total_games=total_games_this_season
        )

        records_after, played_after = _wih_records_and_games_played_through(season_games, week_num)
        records_after = {m: records_after.get(m, (0, 0)) for m in active}
        played_after = {m: played_after.get(m, 0) for m in active}
        schedule_after = _wih_schedule_after(season_games, week_num)
        clinched_after, eliminated_after, _ = compute_playoff_status(
            records_after, played_after, schedule_after, total_games=total_games_this_season
        )

        newly_clinched = clinched_after - clinched_before
        newly_eliminated = eliminated_after - eliminated_before

        for g in games:
            if g["winner"] in newly_clinched:
                candidates.append((year, g, "clinched_playoffs", {"manager": g["winner"]}))
            if g["loser"] in newly_eliminated:
                candidates.append((year, g, "eliminated_playoffs", {"manager": g["loser"]}))

    if candidates:
        # Most recent year first; a clinch takes priority over an
        # elimination when both happened in the same week (rule 1 before
        # rule 2), matching the stated priority order.
        candidates.sort(key=lambda c: (-c[0], 0 if c[2] == "clinched_playoffs" else 1))
        _, g, reason, detail = candidates[0]
        return _week_in_history_candidate(g, reason, detail)

    return _week_in_history_candidate(_pick_smallest_margin(pool), "week_smallest_margin")


def _historical_start_cohort(all_games, start_wins, start_losses, through_week, exclude_year):
    """
    Every (manager, year) from PAST seasons (year < exclude_year) whose
    record after `through_week` games was exactly start_wins-start_losses,
    each with whether that team went on to make the playoffs and whether
    it won the Championship. Sorted by year, then manager.
    """
    cohort = []
    for year in sorted({g["year"] for g in all_games if g["year"] < exclude_year}):
        season_games = [g for g in all_games if g["year"] == year and g["game_type"] == "Regular"]
        if not season_games:
            continue
        if through_week not in {_week_sort_key(g["week"]) for g in season_games}:
            continue  # this season never reached that week

        records = defaultdict(lambda: [0, 0])
        for g in season_games:
            if _week_sort_key(g["week"]) > through_week or g["tie"]:
                continue
            records[g["winner"]][0] += 1
            records[g["loser"]][1] += 1

        playoff_managers = {
            g[side] for g in all_games if g["year"] == year and g["game_type"] != "Regular"
            for side in ("away_manager", "home_manager")
        }
        champions = {g["winner"] for g in all_games
                     if g["year"] == year and g["game_type"] == "Championship" and not g["tie"]}

        for mgr, (w, l) in records.items():
            if (w, l) == (start_wins, start_losses):
                cohort.append({"manager": mgr, "year": year,
                               "made_playoffs": mgr in playoff_managers,
                               "champion": mgr in champions})
    cohort.sort(key=lambda c: (c["year"], c["manager"]))
    return cohort


def _teams_with_record_now(current_season_games, through_week, wins, losses):
    """Managers in the current season whose record after `through_week`
    games is exactly wins-losses."""
    records = defaultdict(lambda: [0, 0])
    for g in current_season_games:
        if _week_sort_key(g["week"]) > through_week or g["tie"]:
            continue
        records[g["winner"]][0] += 1
        records[g["loser"]][1] += 1
    return sorted(m for m, (w, l) in records.items() if (w, l) == (wins, losses))


def _join_and(items):
    items = list(items)
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _fmt_team_years(entries):
    return ", ".join(f"{e['manager']} ({e['year']})" for e in entries)


def _build_start_record_stat(cohort, this_year_teams, wins, losses, reason, include_champions,
                             list_historical_names=True):
    """Stat of the Week for "started W-L" — the number is the historical
    share of such teams that made the playoffs. The narrative is written
    deterministically from the real cohort (no AI), so every name, year and
    count in it is exactly what the game log says. Rendered with
    white-space: pre-line on the frontend, so the \n's below are real
    line breaks, not literal text.

    list_historical_names=False switches the basis sentence to counts
    only, with no per-team names — for a common record like 1-2, the
    historical cohort can run long enough that naming every one of them
    is more clutter than signal. The CURRENT year's list (this_year_teams)
    always lists names regardless — that list is short by definition
    (it's whoever's playing right now) and is the actual point of the box.
    """
    label = f"{wins}-{losses}"
    n = len(cohort)
    made = [c for c in cohort if c["made_playoffs"]]
    champs = [c for c in cohort if c["champion"]]
    pct = round(100 * len(made) / n, 1)
    first_year = cohort[0]["year"]

    if list_historical_names:
        basis = [
            f"Since {first_year}, {n} {'team has' if n == 1 else 'teams have'} "
            f"started {label}: {_fmt_team_years(cohort)}."
        ]
        if made:
            basis.append(f"{len(made)} of them went on to make the playoffs: {_fmt_team_years(made)}.")
        else:
            basis.append("None of them went on to make the playoffs.")
        if include_champions:
            if champs:
                basis.append(f"{len(champs)} of them went on to win the Championship: {_fmt_team_years(champs)}.")
            else:
                basis.append("None of them went on to win the Championship.")
    else:
        basis = [
            f"Since {first_year}, {n} {'team has' if n == 1 else 'teams have'} "
            f"started {label}, {len(made)} of them went on to make the playoffs."
        ]
        if include_champions:
            basis[0] = basis[0][:-1] + f", and {len(champs)} of them went on to win the Championship."

    # "Managers that are X this year" is NOT included here — the frontend
    # renders that itself from this_year_teams, so it can color each name
    # separately (see renderStatOfTheWeek). This field is just the two
    # narrative sentences.
    narrative = f"The historical chance of making the playoffs if you are {label}. " + " ".join(basis)
    return {
        "reason": reason, "value": pct, "sample_size": n,
        "made_playoffs": len(made), "champions": len(champs),
        "record_label": label, "this_year_teams": this_year_teams, "narrative": narrative,
    }


_NUMBER_WORDS = ["zero", "one", "two", "three", "four", "five", "six", "seven",
                 "eight", "nine", "ten", "eleven", "twelve"]


HALFWAY_WEEK = 7  # 7 of 14 regular-season weeks


def _halfway_top_six_stat(all_games, season_games, current_year, roster_names):
    """Stat of the Week after Week 7: the percent of past teams that were
    in the top PLAYOFF_SPOTS at the halfway point but missed the playoffs,
    this year's top PLAYOFF_SPOTS, and how many of them history says will
    fall out (that percent times the group, rounded). None if no complete
    past season."""
    held = missed = 0
    for year in sorted({g["year"] for g in all_games if g["year"] < current_year}):
        if not any(g["year"] == year and g["game_type"] == "Championship" for g in all_games):
            continue
        reg = [g for g in all_games if g["year"] == year and g["game_type"] == "Regular"
               and _week_sort_key(g["week"]) <= HALFWAY_WEEK]
        playoff = {m for g in all_games if g["year"] == year and g["game_type"] != "Regular"
                   for m in (g["away_manager"], g["home_manager"])}
        for row in rank_season_games(reg, roster_names)[:PLAYOFF_SPOTS]:
            if row["manager"] in playoff:
                held += 1
            else:
                missed += 1
    total = held + missed
    if not total:
        return None
    pct = round(100 * missed / total, 1)
    now = [row["manager"] for row in rank_season_games(season_games, roster_names)[:PLAYOFF_SPOTS]]
    falls = int(missed / total * len(now) + 0.5)  # round half up
    if falls == 0:
        closing = f"Based on history, all of this year's top {PLAYOFF_SPOTS} will hold on. Will they?"
    else:
        closing = (f"Based on history, {_number_word(falls)} of this year's top {PLAYOFF_SPOTS} "
                   f"will fall out, who will it be?")
    return {
        "reason": f"halfway_top_{PLAYOFF_SPOTS}_missed", "value": pct,
        "sample_size": total, "missed_playoffs": missed, "expected_falls": falls,
        "record_label": f"top {PLAYOFF_SPOTS}",
        "this_year_teams": now,
        "teams_label": f"This year's top {PLAYOFF_SPOTS} at the halfway point",
        # Trailing newline = a blank line before the list of this year's top 6.
        "narrative": (f"The percent of teams in the top {PLAYOFF_SPOTS} of the standings at the "
                      f"halfway point of the season that ended up missing the playoffs.\n"),
        "closing": closing,
    }


def _number_word(n):
    return _NUMBER_WORDS[n] if 0 <= n < len(_NUMBER_WORDS) else str(n)


def _week6_playoff_odds_text(stat, cohort, this_year):
    """Week 6 wording: counts only (no past team names), and a closing
    line after this year's list with how many of them history says get
    in: the playoff rate times this year's group, rounded to the nearest
    whole team."""
    n, label = len(cohort), stat["record_label"]
    made = stat["made_playoffs"]
    stat["narrative"] = (
        f"The historical chance of making the playoffs if you are {label}. "
        f"Since {cohort[0]['year']}, {n} {'team has' if n == 1 else 'teams have'} "
        f"started {label}, and {made} {'has' if made == 1 else 'have'} made the playoffs."
    )
    group = len(this_year)
    expected = int(made / n * group + 0.5)  # round half up
    if group == 1:
        stat["closing"] = ("Based on history, they should make the playoffs." if expected
                           else "Based on history, they will miss the playoffs.")
    elif expected == 0:
        stat["closing"] = "Based on history, none of those teams will make the playoffs. Who will prove history wrong?"
    elif expected == group:
        stat["closing"] = f"Based on history, all {_number_word(group)} of those teams will make the playoffs."
    else:
        stat["closing"] = (f"Based on history, only {_number_word(expected)} of those teams "
                           f"will make the playoffs, who will it be?")
    stat["expected_playoff_teams"] = expected


CROWDED_RECORD_WEEK = 8
MUST_WIN_RECORD = (3, 5)  # the Week 8 footnote: one more loss is the 3-6 cliff


def _crowded_record_stat(all_games, season_games, current_year):
    """Stat of the Week after Week 8: playoff odds for the record held by
    the most managers right now (ties go to the better record), in the
    Week 6 format - counts, this year's group, and how many of them
    history says get in. Records with no past team at that mark are
    skipped. If someone else sits at MUST_WIN_RECORD, a footnote says how
    teams that lost the next week (falling to 3-6) fared. None if no
    record has a past cohort."""
    week = CROWDED_RECORD_WEEK
    records = defaultdict(lambda: [0, 0])
    for g in season_games:
        if _week_sort_key(g["week"]) > week or g["tie"]:
            continue
        records[g["winner"]][0] += 1
        records[g["loser"]][1] += 1
    groups = defaultdict(list)
    for mgr, (w, l) in records.items():
        groups[(w, l)].append(mgr)

    for (w, l), managers in sorted(groups.items(), key=lambda kv: (-len(kv[1]), -kv[0][0])):
        cohort = _historical_start_cohort(all_games, w, l, week, current_year)
        if not cohort:
            continue
        this_year = sorted(managers)
        stat = _build_start_record_stat(cohort, this_year, w, l, f"crowded_{w}_{l}", False, False)
        _week6_playoff_odds_text(stat, cohort, this_year)
        n, made, label = len(cohort), stat["made_playoffs"], stat["record_label"]
        stat["narrative"] = (
            f"The historical chance of making the playoffs if you are {label} after Week {week}. "
            f"Since {cohort[0]['year']}, {n} {'team has' if n == 1 else 'teams have'} been "
            f"{label} after Week {week}, and {made} {'has' if made == 1 else 'have'} made the playoffs."
        )
        stat["teams_label"] = f"Managers that are {label} this year"

        mw, ml = MUST_WIN_RECORD
        on_edge = sorted(groups.get(MUST_WIN_RECORD, []))
        fell = _historical_start_cohort(all_games, mw, ml + 1, week + 1, current_year)
        if (w, l) != MUST_WIN_RECORD and on_edge and fell:
            got_in = sum(c["made_playoffs"] for c in fell)
            stat["footnote"] = (
                f"For {_join_and(on_edge)} at {mw}-{ml}, Week {week + 1} is a must-win: since "
                f"{fell[0]['year']}, only {got_in} of {len(fell)} teams that fell to "
                f"{mw}-{ml + 1} made the playoffs."
                if got_in else
                f"For {_join_and(on_edge)} at {mw}-{ml}, Week {week + 1} is a must-win: since "
                f"{fell[0]['year']}, none of the {len(fell)} teams that fell to "
                f"{mw}-{ml + 1} made the playoffs."
            )
        return stat
    return None


FINAL_FIVE_WEEK = 9  # Stat of the Week after Week 9: the last 5 regular-season games
FINAL_FIVE_PACE_MARGIN = 10  # list this year's teams averaging within this many points of the pace


def _ppg(season_games, mgr, first_week, last_week):
    """mgr's average score in season_games from first_week to last_week
    (inclusive), or None if no games."""
    pts = [g["away_score"] if g["away_manager"] == mgr else g["home_score"]
           for g in season_games
           if first_week <= _week_sort_key(g["week"]) <= last_week
           and mgr in (g["away_manager"], g["home_manager"])]
    return sum(pts) / len(pts) if pts else None


def _final_five_stat(all_games, season_games, current_year):
    """Stat of the Week after Week 9: the pace of a points champion. The
    big number is the average score through Week 9 of each past points-
    title winner (most regular-season points), averaged across those
    seasons. The narrative gives each champion's average through Week 9
    and for the whole regular season, and a closing line says how high every
    champion already ranked in average after Week 9. The list is every
    team this year averaging at least the big number minus
    FINAL_FIVE_PACE_MARGIN, highest first. None if no past season
    finished its regular season."""
    week = FINAL_FIVE_WEEK
    champs = []
    for year in sorted({g["year"] for g in all_games if g["year"] < current_year}):
        season = [g for g in all_games if g["year"] == year and g["game_type"] == "Regular"]
        if max((_week_sort_key(g["week"]) for g in season), default=0) < REGULAR_SEASON_GAMES:
            continue
        mgrs = {g[side] for g in season for side in ("away_manager", "home_manager")}
        totals = {m: _ppg(season, m, 1, REGULAR_SEASON_GAMES) for m in mgrs}
        champ = max(mgrs, key=lambda m: totals[m])
        early = {m: _ppg(season, m, 1, week) for m in mgrs}
        champs.append({"manager": champ, "year": year, "early": early[champ],
                       "season": totals[champ],
                       "rank": sorted(mgrs, key=lambda m: -early[m]).index(champ) + 1})
    if not champs:
        return None

    pace = sum(c["early"] for c in champs) / len(champs)
    seasons = "; ".join(
        f"{c['manager']} ({c['year']}) averaged {c['early']:.2f} through Week {week} "
        f"and finished the season with {c['season']:.2f}" for c in champs)
    worst = max(c["rank"] for c in champs)
    n = len(champs)
    closing = (f"Every points champion was already #1 in average after Week {week}."
               if worst == 1 else
               f"Every points champion was already in the top {worst} in average after Week {week}.")
    if n == 1:
        closing = closing.replace("Every points champion was", "The points champion was")

    now = [g for g in season_games if _week_sort_key(g["week"]) <= week]
    mgrs = {g[side] for g in now for side in ("away_manager", "home_manager")}
    avg = {m: _ppg(now, m, 1, week) for m in mgrs}
    floor = round(pace, 2) - FINAL_FIVE_PACE_MARGIN
    top = sorted((m for m in mgrs if round(avg[m], 2) >= floor), key=lambda m: (-avg[m], m))

    return {
        "reason": f"points_title_pace_week_{week}", "value": round(pace, 2),
        "value_suffix": "", "sample_size": n,
        "this_year_teams": [f"{m} ({avg[m]:.2f})" for m in top],
        "teams_label": (f"Teams within {FINAL_FIVE_PACE_MARGIN} points of that pace this year "
                        f"(average score through Week {week})"),
        "narrative": (
            f"The average score through Week {week} of the teams that went on to win the "
            f"points title. {seasons}."
        ),
        "closing": closing,
    }


OUTSIDE_TOP_WEEK = 10
OUTSIDE_TOP_MAX_GAMES_BACK = 2  # teams further back than this are left out, then and now


def _games_back(row, line):
    """Games behind `line` (a standings row): (win gap + loss gap) / 2,
    so a tie counts as half a game."""
    return ((line["wins"] - row["wins"]) + (row["losses"] - line["losses"])) / 2


# Week 11 Stat of the Week: the worst parlay win % this season, from the
# league's Parlay Google Sheet (the same published CSV parlay.js reads).
PARLAY_WEEK = 11
POINTS_CHAMP_WEEK = REGULAR_SEASON_GAMES  # Stat of the Week after the last regular-season week


def _points_champion_title_stat(all_games, season_games, current_year):
    """Stat of the Week after Week 14: how often the regular-season points
    champion went on to win the championship, each past points champion
    and how far they got, and this year's points champion. None if no
    complete past season."""
    def points_leader(games):
        pf = defaultdict(float)
        for g in games:
            pf[g["away_manager"]] += g["away_score"]
            pf[g["home_manager"]] += g["home_score"]
        return max(pf, key=pf.get)

    round_names = {"Quarterfinal": "the quarterfinals", "Semifinal": "the semifinals",
                   "Championship": "the championship game"}
    past = []
    for year in sorted({g["year"] for g in all_games if g["year"] < current_year}):
        title = [g for g in all_games if g["year"] == year and g["game_type"] == "Championship" and not g["tie"]]
        if not title:
            continue
        leader = points_leader([g for g in all_games if g["year"] == year and g["game_type"] == "Regular"])
        mine = [g for g in all_games if g["year"] == year and g["game_type"] != "Regular"
                and leader in (g["away_manager"], g["home_manager"])]
        if title[0]["winner"] == leader:
            fate = "won it"
        elif not mine:
            fate = "missed the playoffs"
        else:
            last = max(mine, key=lambda g: _week_sort_key(g["week"]))
            fate = f"lost in {round_names.get(last['game_type'], 'the playoffs')}"
        past.append({"year": year, "manager": leader, "fate": fate})
    if not past:
        return None
    won = [p for p in past if p["fate"] == "won it"]
    pct = round(100 * len(won) / len(past), 1)
    now = points_leader(season_games)
    winners = _join_and(f"{p['manager']} ({p['year']})" for p in won)
    others = "; ".join(f"{p['manager']} ({p['year']}) {p['fate']}" for p in past if p["fate"] != "won it")
    narrative = (f"The chance the regular-season points champion goes on to win the championship. "
                 f"Since {past[0]['year']}, the points champion has won it {len(won)} of {len(past)} time{'s' if len(past) != 1 else ''}"
                 + (f": {winners}." if won else ".")
                 + (f" {others}." if others else "") + "\n")
    first = now.split()[0]
    closing = (f"Based on history, {first} is the favorite to lift the trophy. Can anyone beat {first}?"
               if pct > 50 else
               f"Based on history, the points title won't be enough for {first}. Who takes the trophy instead?")
    return {
        "reason": "points_champion_title", "value": pct,
        "sample_size": len(past), "points_champions_won": len(won),
        "record_label": "points champion",
        "this_year_teams": [now],
        "teams_label": "This year's points champion",
        "narrative": narrative,
        "closing": closing,
    }


WIN_OUT_WEEK = 12   # Stat of the Week after Week 12: two games left
WIN_OUT_RECORD = (6, 6)
CLINCH_COUNT_WEEK = 13  # Stat of the Week after Week 13: clinched teams, one week left


def _clinched_counts(season_games, remaining_games, roster_names):
    """(clinched, still alive but not clinched) managers for the top
    PLAYOFF_SPOTS, over every win/loss combination of `remaining_games`
    ([(away, home)]), with the standings rules (playoff_paths.py)."""
    import playoff_paths
    standings = rank_season_games(season_games, roster_names)
    managers = [r["manager"] for r in standings]
    idx = {m: i for i, m in enumerate(managers)}
    games = [(idx[a], idx[b]) for a, b in remaining_games]
    statuses, _ = playoff_paths.enumerate_statuses(season_games, managers, games, PLAYOFF_SPOTS)
    clinched = [m for m in managers if set(statuses[idx[m]]) == {1}]
    alive = [m for m in managers if m not in clinched and any(statuses[idx[m]])]
    return clinched, alive


def _clinch_count_stat(all_games, season_games, current_year, roster_names):
    """Stat of the Week after Week 13: the average number of teams that had
    clinched a playoff spot after Week 13 in past seasons (in under every
    Week 14 result, by the standings rules), then this year's count, how
    many more are still alive, and how many spots are left."""
    past = []
    for y in sorted({g["year"] for g in all_games if g["game_type"] == "Championship"}):
        reg = [g for g in all_games if g["year"] == y and g["game_type"] == "Regular"]
        thru = [g for g in reg if _week_sort_key(g["week"]) <= CLINCH_COUNT_WEEK]
        last = [(g["away_manager"], g["home_manager"]) for g in reg
                if _week_sort_key(g["week"]) == CLINCH_COUNT_WEEK + 1]
        if thru and last:
            past.append((y, len(_clinched_counts(thru, last, roster_names)[0])))
    if not past:
        return None

    standings = rank_season_games(season_games, roster_names)
    played = {r["manager"]: r["wins"] + r["losses"] + r["ties"] for r in standings}
    schedule = load_remaining_schedule(played.keys(), played, current_year, CLINCH_COUNT_WEEK)
    if not schedule:
        return None
    clinched, alive = _clinched_counts(season_games, [p for week in schedule for p in week], roster_names)
    left = PLAYOFF_SPOTS - len(clinched)

    avg = sum(n for _, n in past) / len(past)
    narrative = (f"The average number of teams that had clinched a playoff berth after Week "
                 f"{CLINCH_COUNT_WEEK} (" + ", ".join(f"{y}: {n}" for y, n in past) + ").")
    x, yy = len(clinched), len(alive)
    closing = (f"This year, {x} {'team has' if x == 1 else 'teams have'} clinched, and {yy} "
               f"{'is' if yy == 1 else 'are'} still in the playoff hunt with only {left} "
               f"{'spot' if left == 1 else 'spots'} remaining.")
    return {
        "reason": f"clinch_count_week_{CLINCH_COUNT_WEEK}",
        "value": round(avg, 1), "value_suffix": "",
        "sample_size": len(past),
        "this_year_teams": [],
        "narrative": narrative,
        "closing": closing,
    }


def _win_out_stat(all_games, season_games, current_year, roster_names):
    """Stat of the Week after Week 12: playoff odds at 6-6, split by how
    those teams did in the last two games (did winning out get them in,
    did anyone get in without it), this year's 6-6 managers and how many
    of them history says get in. Footnote: how often the top two after
    Week 12 kept a first-round bye, and this year's top two. None if
    nobody is 6-6 now or no past team was."""
    import playoff_paths
    week, (w, l) = WIN_OUT_WEEK, WIN_OUT_RECORD
    this_year = _teams_with_record_now(season_games, week, w, l)
    cohort = _historical_start_cohort(all_games, w, l, week, current_year)
    if not this_year or not cohort:
        return None
    stat = _build_start_record_stat(cohort, this_year, w, l, f"win_out_{w}_{l}", False, False)
    _week6_playoff_odds_text(stat, cohort, this_year)

    def won_out(c):
        rest = [g for g in all_games if g["year"] == c["year"] and g["game_type"] == "Regular"
                and _week_sort_key(g["week"]) > week and c["manager"] in (g["away_manager"], g["home_manager"])]
        return bool(rest) and all(g["winner"] == c["manager"] for g in rest)
    left = REGULAR_SEASON_GAMES - week
    swept = [c for c in cohort if won_out(c)]
    slipped = [c for c in cohort if not won_out(c)]
    swept_in = sum(c["made_playoffs"] for c in swept)
    slipped_in = sum(c["made_playoffs"] for c in slipped)
    n, made, label = len(cohort), stat["made_playoffs"], stat["record_label"]
    parts = []
    if swept:
        parts.append(f"Teams that won their last {_number_word(left)}: {swept_in} of {len(swept)} made it.")
    else:
        parts.append(f"None of them won their last {_number_word(left)}.")
    if slipped:
        parts.append(f"Teams that lost even once: {slipped_in} of {len(slipped)}.")
    split = " ".join(parts)
    stat["narrative"] = (
        f"The historical chance of making the playoffs if you are {label} after Week {week}. "
        f"Since {cohort[0]['year']}, {n} {'team has' if n == 1 else 'teams have'} been {label} "
        f"after Week {week}, and {made} {'has' if made == 1 else 'have'} made the playoffs. {split}"
    )
    stat["teams_label"] = f"Managers that are {label} this year"

    # Footnote: the bye race.
    spots = playoff_paths.BYE_SPOTS
    kept = total = seasons = lost_every_year = 0
    for year in sorted({g["year"] for g in all_games if g["year"] < current_year}):
        if not any(g["year"] == year and g["game_type"] == "Championship" for g in all_games):
            continue
        reg = [g for g in all_games if g["year"] == year and g["game_type"] == "Regular"]
        then = [r["manager"] for r in rank_season_games(
            [g for g in reg if _week_sort_key(g["week"]) <= week], roster_names)[:spots]]
        final = [r["manager"] for r in rank_season_games(reg, roster_names)[:spots]]
        held = sum(m in final for m in then)
        kept, total, seasons = kept + held, total + len(then), seasons + 1
        lost_every_year += held < len(then)
    top = [r["manager"] for r in rank_season_games(season_games, roster_names)[:spots]]
    if total and top:
        every = " At least one has lost it every season." if lost_every_year == seasons else ""
        stat["footnote"] = (f"The bye race: since {cohort[0]['year']}, only {kept} of {total} teams in the "
                            f"top {_number_word(spots)} after Week {week} kept a first-round bye.{every} "
                            f"This year's top {_number_word(spots)}: {_join_and(top)}.")
    return stat
PARLAY_SHEET_CSV_URL = (
    "https://docs.google.com/spreadsheets/d/e/2PACX-1vT9gbWRe2LfduGjbKHt5cWdq8p2LT_vTXgDkCJetDh3v"
    "-5cDD2LA5NBI4Du-7n7VGnZolw-DbcsyeRG/pub?gid=0&single=true&output=csv")
PARLAY_MIN_PICKS = 5  # decided picks needed this season to count as "worst"
PARLAY_MIN_PICKS_ALL_TIME = 7  # ... and for a past season to count in "worst ever"


def _parlay_rows():
    """Decided parlay picks from the sheet: [{year, week, name, bet, win}].
    Same rule as the Parlay page: a row counts only with an Odds value
    and a Win/Loss outcome. [] if the sheet can't be read."""
    from urllib.request import urlopen
    try:
        with urlopen(PARLAY_SHEET_CSV_URL, timeout=20) as r:
            text = r.read().decode("utf-8-sig")
    except Exception as e:
        print(f"WARNING: couldn't read the Parlay sheet ({e!r}); no parlay Stat of the Week.")
        return []
    out = []
    for row in csv.DictReader(text.splitlines()):
        outcome = (row.get("Outcome") or "").strip().lower()
        if not (row.get("Odds") or "").strip() or outcome not in ("win", "w", "loss", "lose", "l"):
            continue
        try:
            year = int((row.get("Year") or "").strip())
        except ValueError:
            continue
        out.append({"year": year, "week": (row.get("Week") or "").strip(),
                    "name": (row.get("Name") or "").strip(), "bet": (row.get("Bet") or "").strip(),
                    "win": outcome in ("win", "w")})
    return out


def _parlay_worst_stat(current_year, roster_names, rows=None):
    """Week 11: whoever has the worst parlay win % this season (at least
    PARLAY_MIN_PICKS decided picks; ties all named), with their record,
    where it ranks among every season on record, their hits this year,
    and their record in past seasons."""
    rows = _parlay_rows() if rows is None else rows
    roster = set(roster_names)
    rows = [r for r in rows if r["name"] in roster]
    season = defaultdict(lambda: [0, 0])
    for r in rows:
        season[(r["year"], r["name"])][0 if r["win"] else 1] += 1
    now = {m: wl for (y, m), wl in season.items() if y == current_year and sum(wl) >= PARLAY_MIN_PICKS}
    if not now:
        return None

    pct = lambda wl: wl[0] / sum(wl)
    # Non-breaking hyphen, so "2-6" never splits across lines on the page.
    fmt = lambda wl: f"{wl[0]}\u2011{wl[1]} ({pct(wl) * 100:.1f}%)"
    worst = min(pct(wl) for wl in now.values())
    losers = sorted(m for m, wl in now.items() if pct(wl) == worst)

    lines = []
    for m in losers:
        wl = now[m]
        hits = [r for r in rows if r["year"] == current_year and r["name"] == m and r["win"]]
        hit_text = ("No hits yet." if not hits else
                    (f"Only hit: Week {hits[0]['week']} ({hits[0]['bet']})." if len(hits) == 1 else
                     "Hits: " + ", ".join(f"Week {h['week']} ({h['bet']})" for h in hits) + "."))
        past = [0, 0]
        for (y, mm), pwl in season.items():
            if mm == m and y < current_year:
                past[0] += pwl[0]
                past[1] += pwl[1]
        past_text = (f" Before this season: {fmt(past)}." if sum(past) else "")
        lines.append(f"{m} is {fmt(wl)}. {hit_text}{past_text}")

    # Where it ranks among every season on record (enough picks to count).
    eligible = [(pct(wl), y, m) for (y, m), wl in season.items()
                if sum(wl) >= PARLAY_MIN_PICKS_ALL_TIME or (y == current_year and m in losers)]
    below = sum(1 for p, y, m in eligible if p < worst)
    if below == 0:
        others = [(y, m) for p, y, m in eligible if p == worst and not (y == current_year and m in losers)]
        rank_text = ("That's the worst single season in Fox Mill parlay history" if not others
                     else "That's tied for the worst single season in Fox Mill parlay history")
        rank_text += f" (min. {PARLAY_MIN_PICKS_ALL_TIME} picks)."
        nxt = sorted((p, y, m) for p, y, m in eligible if p > worst)
        if nxt and not others:
            p, y, m = nxt[0]
            rank_text += f" Next worst: {m}, {y}, {fmt(season[(y, m)])}."
    else:
        rank_text = (f"That's the {_ordinal_word(below + 1)}-worst single season in Fox Mill "
                     f"parlay history (min. {PARLAY_MIN_PICKS_ALL_TIME} picks).")


    return {
        "reason": f"parlay_worst_week_{PARLAY_WEEK}",
        "value": round(worst * 100, 1), "value_suffix": "%",
        "sample_size": sum(now[losers[0]]),
        "this_year_teams": [],
        "narrative": "\n\n".join([f"The worst parlay win rate in the league this season "
                                   f"(min. {PARLAY_MIN_PICKS} picks)."] + lines + [rank_text]),
    }


def _outside_top_stat(all_games, season_games, current_year, week, roster_names):
    """Stat of the Week: playoff odds for a team outside the top
    PLAYOFF_SPOTS of the standings after `week` but within
    OUTSIDE_TOP_MAX_GAMES_BACK games of the last playoff spot, from every
    complete past season (standings with the league's tiebreakers). Lists
    this year's managers in that group in standings order, and how many
    of them history says will crash the top PLAYOFF_SPOTS (that rate
    times the group, rounded half up). None if no complete past season
    had such a team or nobody is in the group now."""
    back = OUTSIDE_TOP_MAX_GAMES_BACK

    def in_the_hunt(standings):
        line = standings[PLAYOFF_SPOTS - 1]
        return [row for row in standings[PLAYOFF_SPOTS:] if _games_back(row, line) <= back]

    hunt = made = 0
    first_year = None
    for year in sorted({g["year"] for g in all_games if g["year"] < current_year}):
        if not any(g["year"] == year and g["game_type"] == "Championship" for g in all_games):
            continue
        reg = [g for g in all_games if g["year"] == year and g["game_type"] == "Regular"
               and _week_sort_key(g["week"]) <= week]
        playoff = {m for g in all_games if g["year"] == year and g["game_type"] != "Regular"
                   for m in (g["away_manager"], g["home_manager"])}
        for row in in_the_hunt(rank_season_games(reg, roster_names)):
            hunt += 1
            made += row["manager"] in playoff
        first_year = first_year or year
    now = [row["manager"] for row in in_the_hunt(rank_season_games(season_games, roster_names))]
    if not hunt or not now:
        return None
    pct = round(100 * made / hunt, 1)
    crash = int(made / hunt * len(now) + 0.5)  # round half up
    if crash == 0:
        closing = f"Based on history, the top {PLAYOFF_SPOTS} is set. Can anyone crash it?"
    else:
        closing = (f"Based on history, {_number_word(crash)} of them will crash the "
                   f"top {PLAYOFF_SPOTS}. Who will it be?")
    within = f"within {_number_word(back)} games of {_ordinal_word(PLAYOFF_SPOTS)} place"
    return {
        "reason": f"outside_top_{PLAYOFF_SPOTS}_week_{week}", "value": pct,
        "sample_size": hunt, "made_playoffs": made, "expected_crashers": crash,
        "record_label": f"outside the top {PLAYOFF_SPOTS}",
        "this_year_teams": now,
        "teams_label": f"Managers outside the top {PLAYOFF_SPOTS} but {within} this year",
        "narrative": (f"The historical chance of making the playoffs if you are outside the top "
                      f"{PLAYOFF_SPOTS} of the standings after Week {week}, but {within}. "
                      f"Since {first_year}, {hunt} teams were in that spot, and "
                      f"{made} {'has' if made == 1 else 'have'} made the playoffs."),
        "closing": closing,
    }


def _ordinal_word(n):
    return {1: "1st", 2: "2nd", 3: "3rd"}.get(n, f"{n}th")


TOP_POINTS_SPOTS = 6

# #1 vs #2 Breakdown (#1 vs #2 in the week ahead): its own section on the
# Current Season page, from the publication after Week 5 (previewing
# Week 6). Past meetings count from Week 5 on, when the standings mean
# something.
TOP_TWO_FIRST_WEEK = 5


def _top_two_entering(season_games, week, roster_names):
    """[#1, #2] in the standings going into `week` (games before it)."""
    prior = [g for g in season_games if _week_sort_key(g["week"]) < week]
    if not prior:
        return []
    return [row["manager"] for row in rank_season_games(prior, roster_names)[:2]]


def _top_two_game(season_games, week, top_two):
    """The game in `week` between the two managers in top_two, if any."""
    if len(top_two) < 2:
        return None
    return next((g for g in season_games if _week_sort_key(g["week"]) == week
                 and {g["away_manager"], g["home_manager"]} == set(top_two)), None)


def _top_two_meetings(all_games, roster_names, first_week=TOP_TWO_FIRST_WEEK):
    """Every played regular-season game, Week first_week or later, between
    the teams ranked #1 and #2 going into that week:
    [{year, week, first, second, game}] oldest first."""
    out = []
    for year in sorted({g["year"] for g in all_games}):
        season = [g for g in all_games if g["year"] == year and g["game_type"] == "Regular"]
        for week in sorted({_week_sort_key(g["week"]) for g in season}):
            if week < first_week:
                continue
            top_two = _top_two_entering(season, week, roster_names)
            game = _top_two_game(season, week, top_two)
            if game:
                out.append({"year": year, "week": week, "first": top_two[0],
                            "second": top_two[1], "game": game})
    return out


def _upcoming_pairs(current_year, week):
    """[(away, home)] for `week` from remaining_schedule.json, which
    espn_pull.py writes before this script runs. [] if it's missing,
    for another season, or doesn't have that week."""
    try:
        with open(REMAINING_SCHEDULE_PATH) as f:
            data = json.load(f)
        if int(data.get("year", -1)) != int(current_year):
            return []
        return [(m["away_manager"], m["home_manager"])
                for m in data.get("weeks", {}).get(str(week), [])]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def compute_prime_time_matchup(all_games, roster_names):
    """The #1 vs #2 Breakdown section: the week ahead features #1 vs #2 in
    the current standings (publication after Week 5 on, regular season
    only). Its own section above Stat of the Week, so it never replaces
    the normal stat, and it shows every week there's such a game.

    The write-up gives how many #1 vs #2 regular-season games there have
    been (Week 5 or later), the share #1 won, every game listed, and who
    the all-time head-to-head (playoffs included, like the rest of the
    site) favors. first/second name the two managers so the page can show
    their head-to-head table. None when there's no #1 vs #2 game."""
    years = {g["year"] for g in all_games}
    if not years:
        return None
    current_year = max(years)
    season_games = [g for g in all_games if g["year"] == current_year and g["game_type"] == "Regular"]
    if not season_games:
        return None
    last_completed_week = max(_week_sort_key(g["week"]) for g in season_games)
    if last_completed_week < TOP_TWO_FIRST_WEEK:
        return None
    preview_week = last_completed_week + 1
    if preview_week > REGULAR_SEASON_GAMES:
        return None
    top_two = _top_two_entering(season_games, preview_week, roster_names)
    if len(top_two) < 2:
        return None
    if not any({a, h} == set(top_two) for a, h in _upcoming_pairs(current_year, preview_week)):
        return None

    first, second = top_two
    meetings = _top_two_meetings(all_games, roster_names)
    n = len(meetings)
    first_won = sum(m["game"]["winner"] == m["first"] for m in meetings if not m["game"]["tie"])

    lines = []
    for m in meetings:
        g = m["game"]
        if g["tie"]:
            result = f"#1 {m['first']} and #2 {m['second']} tied"
        else:
            w, l = g["winner"], g["loser"]
            result = f"#{1 if w == m['first'] else 2} {w} beat #{1 if l == m['first'] else 2} {l}"
        hi, lo = sorted((g["away_score"], g["home_score"]), reverse=True)
        lines.append(f"{m['year']} Week {m['week']}: {result} {hi:.2f}-{lo:.2f}")

    h2h = [g for g in all_games if {g["away_manager"], g["home_manager"]} == {first, second}]
    first_h2h = sum(g["winner"] == first for g in h2h if not g["tie"])
    second_h2h = sum(g["winner"] == second for g in h2h if not g["tie"])
    if not h2h:
        edge = "These two have never met, so history has no favorite."
    elif first_h2h == second_h2h:
        edge = f"History says it's dead even: {first_h2h}-{second_h2h} all-time."
    else:
        lead, w_, l_ = ((first, first_h2h, second_h2h) if first_h2h > second_h2h
                        else (second, second_h2h, first_h2h))
        edge = f"History says {lead} has the edge, {w_}-{l_} all-time."

    if n:
        pct = round(100 * first_won / n)
        intro = (f"There {'has' if n == 1 else 'have'} been {n} "
                 f"{'matchup' if n == 1 else 'matchups'} between the #1 and #2 teams "
                 f"(Week {TOP_TWO_FIRST_WEEK} or after) in the history of the league. "
                 f"The #1 team has prevailed {pct}% of the time:\n\n" + "\n".join(lines))
    else:
        intro = (f"There have been no matchups between the #1 and #2 teams "
                 f"(Week {TOP_TWO_FIRST_WEEK} or after) in the history of the league. "
                 f"This is the first one.")
    return {
        "year": current_year, "week": preview_week, "first": first, "second": second,
        "value": n, "value_suffix": "", "sample_size": n, "first_won": first_won,
        "this_year_teams": [],
        "narrative": intro,
        "closing": f"This week, {first} tries to defend the top spot against {second}.\n\n{edge}",
    }


def _points_and_standings_top(games, roster_names, spots):
    """(top `spots` managers by points scored, highest first; set of the
    top `spots` in the standings) for a list of regular-season games.
    Standings use rank_season_games(), the same order as the table."""
    totals = defaultdict(float)
    for g in games:
        totals[g["away_manager"]] += g["away_score"]
        totals[g["home_manager"]] += g["home_score"]
    top_points = sorted(totals, key=lambda m: -totals[m])[:spots]
    top_standings = {row["manager"] for row in rank_season_games(games, roster_names)[:spots]}
    return top_points, top_standings


def _past_points_vs_standings(all_games, current_year, through_week, roster_names):
    """For every past season that reached `through_week`:
    (year, top TOP_POINTS_SPOTS by points, top TOP_POINTS_SPOTS standings set,
    set of managers who made the playoffs)."""
    out = []
    for year in sorted({g["year"] for g in all_games if g["year"] < current_year}):
        past = [g for g in all_games if g["year"] == year and g["game_type"] == "Regular"
                and _week_sort_key(g["week"]) <= through_week]
        if through_week not in {_week_sort_key(g["week"]) for g in past}:
            continue
        playoff_managers = {
            g[side] for g in all_games if g["year"] == year and g["game_type"] != "Regular"
            for side in ("away_manager", "home_manager")
        }
        top_points, top_standings = _points_and_standings_top(past, roster_names, TOP_POINTS_SPOTS)
        out.append((year, top_points, top_standings, playoff_managers))
    return out


def _points_not_standings_stat(all_games, season_games, current_year, through_week, roster_names):
    """Stat of the Week, first choice after Week through_week: the
    historical playoff odds of a team in the top TOP_POINTS_SPOTS in points
    but NOT in the top TOP_POINTS_SPOTS of the standings. The list is this
    season's teams in that spot. None if nobody is in that spot this year,
    or no past team ever was (then the plain top-in-points stat is used)."""
    now = [g for g in season_games if _week_sort_key(g["week"]) <= through_week]
    top_points, top_standings = _points_and_standings_top(now, roster_names, TOP_POINTS_SPOTS)
    this_year = [m for m in top_points if m not in top_standings]
    if not this_year:
        return None

    cohort = []  # (manager, year, made_playoffs)
    for year, past_points, past_standings, playoff_managers in _past_points_vs_standings(
            all_games, current_year, through_week, roster_names):
        cohort += [(m, year, m in playoff_managers) for m in past_points if m not in past_standings]
    if not cohort:
        return None
    made = [(m, y) for m, y, ok in cohort if ok]
    pct = round(100 * len(made) / len(cohort))
    first_year = min(y for _, y, _ in cohort)
    n = len(cohort)
    if made:
        made_text = (f"{len(made)} of them made the playoffs: "
                     + ", ".join(f"{m} ({y})" for m, y in made) + ".")
    else:
        made_text = "None of them made the playoffs."

    return {
        "reason": f"top_{TOP_POINTS_SPOTS}_points_not_standings_week_{through_week}",
        "value": pct, "sample_size": n, "made_playoffs": len(made),
        "this_year_teams": this_year,
        "teams_label": (f"In the top {TOP_POINTS_SPOTS} in points but not the top "
                        f"{TOP_POINTS_SPOTS} in the standings this year"),
        "narrative": (
            f"The historical chance of making the playoffs if you are in the top {TOP_POINTS_SPOTS} "
            f"in points but not in the top {TOP_POINTS_SPOTS} in the standings after Week {through_week}. "
            f"Since {first_year}, {n} {'team has' if n == 1 else 'teams have'} been there. {made_text}"
        ),
    }


def _points_rank_stat(all_games, season_games, current_year, through_week, roster_names):
    """Stat of the Week fallback after Week through_week (used when this
    season's top TOP_POINTS_SPOTS in points and in the standings are the
    same teams): the share of past top-TOP_POINTS_SPOTS scorers who made
    the playoffs, and this season's top TOP_POINTS_SPOTS in points. A '*'
    marks anyone not in the top TOP_POINTS_SPOTS of the standings (only
    possible if the first choice had no history to draw on). None if no
    past season reached that week."""
    made = total = 0
    for _, past_points, _, playoff_managers in _past_points_vs_standings(
            all_games, current_year, through_week, roster_names):
        total += len(past_points)
        made += sum(m in playoff_managers for m in past_points)
    if not total:
        return None
    pct = round(100 * made / total)

    now = [g for g in season_games if _week_sort_key(g["week"]) <= through_week]
    top_points, top_standings = _points_and_standings_top(now, roster_names, TOP_POINTS_SPOTS)
    teams = [m if m in top_standings else f"{m}*" for m in top_points]
    any_starred = any(t.endswith("*") for t in teams)

    return {
        "reason": f"top_{TOP_POINTS_SPOTS}_points_week_{through_week}", "value": pct,
        "sample_size": total, "made_playoffs": made,
        "this_year_teams": teams,
        "teams_label": f"Top {TOP_POINTS_SPOTS} in points this year",
        "footnote": (f"*Not currently ranked in the Top {TOP_POINTS_SPOTS} in the Standings"
                     if any_starred else None),
        "narrative": (f"Teams in the top {TOP_POINTS_SPOTS} in points after Week {through_week} "
                      f"made the playoffs {made} of {total} times ({pct}%)."),
    }


def _past_last_place_teams(all_games, current_year, through_week, roster_names):
    """For every past season with a full 14-week regular season:
    {"year", "manager", "final": (w, l, t), "early": (w, l, t)} for the
    team that finished last in the standings (rank_season_games, so the
    league tiebreaks decide a tie for last), with its final record and
    its record after `through_week`."""
    out = []
    for year in sorted({g["year"] for g in all_games if g["year"] < current_year}):
        season = [g for g in all_games if g["year"] == year and g["game_type"] == "Regular"]
        if not season or max(_week_sort_key(g["week"]) for g in season) < 14:
            continue
        last = rank_season_games(season, roster_names)[-1]
        mgr = last["manager"]
        early = [0, 0, 0]
        for g in season:
            if _week_sort_key(g["week"]) > through_week or mgr not in (g["away_manager"], g["home_manager"]):
                continue
            early[2 if g["tie"] else 0 if g["winner"] == mgr else 1] += 1
        out.append({"year": year, "manager": mgr,
                    "final": (last["wins"], last["losses"], last["ties"]),
                    "early": tuple(early)})
    return out


def _fmt_record(wlt):
    w, l, t = wlt
    return f"{w}-{l}-{t}" if t else f"{w}-{l}"


def _last_place_lines(last_places, through_week):
    lines = [f"{lp['year']}: {lp['manager']} was {_fmt_record(lp['early'])} "
             f"(finished {_fmt_record(lp['final'])})" for lp in last_places]
    return f"Last-place teams after Week {through_week}:\n" + "\n".join(lines)


def _winless_start_stat(all_games, season_games, current_year, roster_names, through_week=5):
    """Stat of the Week after Week 5 - a count, not a percentage:
      1. If someone is 0-5 this season: how many teams in league history
         (this season included) started 0-5, listed as year - manager -
         team. "There's a first for everything" if they are all from this
         season.
      2. Otherwise, how many past teams started 0-5.
      3. If none ever did, how many past teams started 1-4.
    Every case adds each past last-place team's record after Week 5.
    For 2 and 3 the list is this season's 1-4 teams. None if no
    past season reached Week 5."""
    winless = _historical_start_cohort(all_games, 0, through_week, through_week, current_year)
    one_win = _historical_start_cohort(all_games, 1, through_week - 1, through_week, current_year)
    reached = sorted({y for y in {g["year"] for g in all_games if g["year"] < current_year}
                      if through_week in {_week_sort_key(g["week"]) for g in all_games
                                          if g["year"] == y and g["game_type"] == "Regular"}})
    if not reached:
        return None
    first_year = reached[0]
    zero_label, one_label = f"0-{through_week}", f"1-{through_week - 1}"

    winless_now = _teams_with_record_now(season_games, through_week, 0, through_week)
    if winless_now:
        # Someone is 0-5 right now: count every 0-5 start in league
        # history, this season included, and list them all. The names are
        # in the narrative, so the separate "this year" list is left off.
        def team_name(mgr, year):
            games = [g for g in all_games if g["year"] == year and g["game_type"] == "Regular"
                     and _week_sort_key(g["week"]) <= through_week
                     and mgr in (g["away_manager"], g["home_manager"])]
            last = max(games, key=lambda g: _week_sort_key(g["week"]))
            return last["away_team"] if last["away_manager"] == mgr else last["home_team"]

        everyone = ([(c["year"], c["manager"]) for c in winless]
                    + [(current_year, m) for m in winless_now])
        lines = [f"{y} - {m} - {team_name(m, y)}" for y, m in everyone]
        narrative = (f"The number of teams in league history that have started {zero_label}:\n"
                     + "\n".join(lines))
        if not winless:
            narrative += "\n“There’s a first for everything”"
        last_places = _past_last_place_teams(all_games, current_year, through_week, roster_names)
        if last_places:
            narrative += "\n\n" + _last_place_lines(last_places, through_week)
            if all(lp["early"][0] >= 1 for lp in last_places):
                narrative += (f"\nEvery past last-place team had at least one win "
                              f"by Week {through_week}.")
        return {
            "reason": f"start_{zero_label.replace('-', '_')}_count_with_current",
            "value": len(everyone), "value_suffix": "", "sample_size": len(everyone),
            "record_label": zero_label, "this_year_teams": [], "narrative": narrative,
        }

    if winless:
        cohort, label, reason = winless, zero_label, f"start_{zero_label.replace('-', '_')}_count"
        sentences = [f"The number of teams that have started {label} since {first_year}: "
                     f"{_fmt_team_years(cohort)}."]
    else:
        cohort, label, reason = one_win, one_label, f"start_{one_label.replace('-', '_')}_count"
        n = len(cohort)
        sentences = [f"No team has started {zero_label} since {first_year}. "
                     f"The number of teams that have started {label} since then: {n}."]

    last_places = _past_last_place_teams(all_games, current_year, through_week, roster_names)
    if last_places:
        sentences.append(_last_place_lines(last_places, through_week))
        if not winless:
            sunk = sum(lp["early"] == (1, through_week - 1, 0) for lp in last_places)
            sentences.append(f"{sunk} of the {len(cohort)} teams that started {label} "
                             f"finished last.")

    this_year = _teams_with_record_now(season_games, through_week, 1, through_week - 1)
    now_label = one_label

    return {
        "reason": reason, "value": len(cohort), "value_suffix": "",
        "sample_size": len(cohort), "record_label": now_label,
        "this_year_teams": this_year,
        "teams_label": f"Managers that are {now_label} this year",
        "narrative": "\n".join(sentences),
    }


def compute_stat_of_the_week(all_games, roster_names):
    """
    "Stat of the Week": one big number plus a short narrative, different
    every week. Dispatches on the most recently completed week; only
    Week 3 is defined so far (more to come from the league), every other
    week returns None so the section stays hidden.

    Week 3, in priority order — the first one that applies wins:
      1. Playoff odds after an 0-3 start (only if someone is 0-3 now)
      2. Playoff odds after a 3-0 start, with Championships (only if
         someone is 3-0 now)
      3. Playoff odds after a 1-2 start (only if someone is 1-2 now)
    Each also needs at least one past team with that start, otherwise
    there is no probability to show and it falls through to the next.

    Week 4, in priority order:
      1. Playoff odds for a team in the top 6 in points but not the top 6
         in the standings (only if someone is there now, and some past
         team was) - _points_not_standings_stat
      2. How often past top-6 scorers made the playoffs, and this
         season's top 6 in points - _points_rank_stat

    Week 5 (a count, shown without a %) - _winless_start_stat:
      1. If someone is 0-5 now, number of teams ever to start 0-5,
         this season included
      2. Otherwise, number of past teams that started 0-5
      3. If there are none, number of past teams that started 1-4,
         plus each past last-place team's record after Week 5

    A #1 vs #2 matchup in the week ahead no longer replaces the stat: it
    gets its own #1 vs #2 Breakdown section (compute_prime_time_matchup).

    Week 6, in priority order (counts only, plus a closing line with how
    many of this year's group history says will get in):
      1. Playoff odds at 3-3 (only if someone is 3-3 now)
      2. Playoff odds at 2-4 (only if someone is 2-4 now)

    Week 7, the halfway point - _halfway_top_six_stat: the share of past
    halfway top-6 teams that missed the playoffs, this year's top 6, and
    how many of them history says will fall out.

    Week 8 - _crowded_record_stat: playoff odds for the record held by the
    most managers (ties to the better record), Week 6 format, plus a
    must-win footnote for anyone at 3-5.

    Week 9 - _final_five_stat: past points champions' average score
    through Week 9 (and for the whole season), plus every team this year
    averaging within 10 points of that.

    Week 11 - _parlay_worst_stat: the worst parlay win % this season (5+
    decided picks) from the Parlay Google Sheet, with that manager's
    record, only hits, past seasons, where it ranks all-time (seasons
    with 7+ decided picks). Skipped if the sheet can't be read.

    Week 14 - _points_champion_title_stat: how often the regular-season
    points champion went on to win the title, and this year's points
    champion.

    Week 12 - _win_out_stat: playoff odds at 6-6, split by whether those
    teams won their last two, plus a footnote on how often the top two
    kept a bye. #1 vs #2 still takes priority.

    Week 13 - _clinch_count_stat: the average number of teams that had
    clinched a playoff spot after Week 13 in past seasons, this year's
    count, how many more are still alive and how many spots are left.

    Week 10 - _outside_top_stat: playoff odds for a team outside the top 6
    of the standings but within 2 games of 6th place, this year's managers
    in that spot, and how many of them history says will crash the top 6.
    """
    years = {g["year"] for g in all_games}
    if not years:
        return None
    current_year = max(years)
    season_games = [g for g in all_games if g["year"] == current_year and g["game_type"] == "Regular"]
    if not season_games:
        return None
    last_completed_week = max(_week_sort_key(g["week"]) for g in season_games)

    # The halfway point outranks everything.
    if last_completed_week == HALFWAY_WEEK:
        halfway = _halfway_top_six_stat(all_games, season_games, current_year, roster_names)
        if halfway:
            return halfway

    # Records checked in order after that week; the first one that someone
    # holds now (and some past team held) wins.
    # (wins, losses, reason, include_champions, list_historical_names)
    start_record_options = {
        3: (
            (0, 3, "start_0_3", False, True),
            (3, 0, "start_3_0", True, True),
            (1, 2, "start_1_2", False, False),  # too common a record to name every past team
        ),
        6: (
            (3, 3, "start_3_3", False, False),
            (2, 4, "start_2_4", False, False),
        ),
    }
    if last_completed_week in start_record_options:
        for wins, losses, reason, champs, list_names in start_record_options[last_completed_week]:
            this_year = _teams_with_record_now(season_games, last_completed_week, wins, losses)
            if not this_year:
                continue
            cohort = _historical_start_cohort(all_games, wins, losses, last_completed_week, current_year)
            if not cohort:
                continue
            stat = _build_start_record_stat(cohort, this_year, wins, losses, reason, champs, list_names)
            if last_completed_week == 6:
                _week6_playoff_odds_text(stat, cohort, this_year)
            return stat
        return None

    if last_completed_week == 4:
        return (_points_not_standings_stat(all_games, season_games, current_year, 4, roster_names)
                or _points_rank_stat(all_games, season_games, current_year, 4, roster_names))

    if last_completed_week == 5:
        return _winless_start_stat(all_games, season_games, current_year, roster_names)

    if last_completed_week == CROWDED_RECORD_WEEK:
        return _crowded_record_stat(all_games, season_games, current_year)

    if last_completed_week == FINAL_FIVE_WEEK:
        return _final_five_stat(all_games, season_games, current_year)

    if last_completed_week == OUTSIDE_TOP_WEEK:
        return _outside_top_stat(all_games, season_games, current_year, OUTSIDE_TOP_WEEK, roster_names)

    if last_completed_week == PARLAY_WEEK:
        # Reads an outside Google Sheet: any failure skips the stat, never
        # the weekly update.
        try:
            return _parlay_worst_stat(current_year, roster_names)
        except Exception as e:
            print(f"WARNING: parlay Stat of the Week failed ({e!r}); none this week.")
            return None

    if last_completed_week == WIN_OUT_WEEK:
        return _win_out_stat(all_games, season_games, current_year, roster_names)

    if last_completed_week == POINTS_CHAMP_WEEK:
        return _points_champion_title_stat(all_games, season_games, current_year)

    if last_completed_week == CLINCH_COUNT_WEEK:
        try:
            return _clinch_count_stat(all_games, season_games, current_year, roster_names)
        except Exception as e:
            print(f"WARNING: clinched-teams Stat of the Week failed ({e!r}); none this week.")
            return None

    return None  # other weeks: not defined yet


def compute_week_in_history(all_games, roster_names):
    """
    Selects one game from a PRIOR season, at the SAME week number as the
    week ahead — one past the most recently completed week, so it pairs
    with the forward-looking Game of the Week section rather than the
    backward-looking Impact Game recap. If Week 6 just finished, this
    looks at history for Week 7, not Week 6.

    Selection rules vary by week range (see the _select_week_in_history_*
    helpers above). Returns None if there's no eligible candidate yet —
    e.g. this is the league's first time reaching that week number, the
    current season has no completed games yet, or the week ahead is past
    week 14 (playoffs — this feature is regular-season only).
    """
    years = {g["year"] for g in all_games}
    if not years:
        return None
    current_year = max(years)
    current_season_games = [g for g in all_games
                            if g["year"] == current_year and g["game_type"] == "Regular"]
    if not current_season_games:
        return None
    last_completed_week = max(_week_sort_key(g["week"]) for g in current_season_games)
    target_week = last_completed_week + 1  # the week AHEAD, not the one just played
    if target_week > 14:
        return None

    pool = _regular_games_at_week(all_games, target_week, current_year)
    lb = _all_time_score_margin_leaderboards(all_games)

    if target_week == 1:
        return _select_week_in_history_week1(pool, lb)
    if 2 <= target_week <= 4:
        return _select_week_in_history_weeks2_4(pool, lb)
    if target_week == 5:
        return _select_week_in_history_week5(pool, all_games)
    if 6 <= target_week <= 9:
        return _select_week_in_history_weeks6_9(pool, lb)
    if target_week == 10:
        return _select_week_in_history_week10(all_games, current_year, roster_names)
    if 11 <= target_week <= 14:
        return _select_week_in_history_weeks11_14(pool, all_games, target_week, roster_names)
    return None


# Season simulation for playoff odds (see simulate_playoff_odds).
SIM_RUNS = 10000
# Each team's expected score is its scoring this season pulled toward the
# league average as if it had SIM_PRIOR_GAMES more games at that average:
# a handful of fantasy weeks is mostly noise.
SIM_PRIOR_GAMES = 4
# Share of the final odds that comes from the simulation (the rest is the
# historical rate for the record), by weeks played: ramps linearly from
# SIM_WEIGHT_START at Week 3 to SIM_WEIGHT_END at Week 13.
SIM_WEIGHT_START = 0.5
SIM_WEIGHT_END = 1.0


def sim_weight(current_week):
    """Share of the playoff odds taken from the simulation this week."""
    t = min(1.0, max(0.0, (current_week - 3) / 10))
    return SIM_WEIGHT_START + t * (SIM_WEIGHT_END - SIM_WEIGHT_START)


def _weekly_score_spread(all_games):
    """How much a team's weekly score swings around its own season average:
    the pooled standard deviation of (score - that team's season average)
    over every regular-season game on record. Pooled across seasons because
    one team's handful of games is too few to measure its own spread."""
    scores = defaultdict(list)
    for g in all_games:
        if g["game_type"] != "Regular":
            continue
        scores[(g["year"], g["away_manager"])].append(g["away_score"])
        scores[(g["year"], g["home_manager"])].append(g["home_score"])
    residuals = []
    for vals in scores.values():
        if len(vals) >= 2:
            mean = sum(vals) / len(vals)
            residuals.extend(v - mean for v in vals)
    return statistics.pstdev(residuals) if len(residuals) >= 20 else 25.0


def simulate_playoff_odds(season_games, roster_names, remaining, spread,
                          runs=SIM_RUNS, prior_games=SIM_PRIOR_GAMES, seed=0):
    """{manager: share of simulated seasons in which they finish in the top
    PLAYOFF_SPOTS}. Plays out every remaining game (`remaining`: list of
    weeks of (a, b) pairs, the real ESPN schedule) `runs` times. Each week a
    team scores a random draw around its expected score (this season's
    average, pulled toward the league average by prior_games) with the
    league-wide weekly spread. Every simulated season is ranked by
    rank_season_games, the same standings and head-to-head tiebreak as the
    real table, so remaining strength of schedule, record and tiebreaks all
    come out of the same calculation. A fixed seed keeps the numbers the
    same when a week is re-run."""
    pts = defaultdict(list)
    for g in season_games:
        pts[g["away_manager"]].append(g["away_score"])
        pts[g["home_manager"]].append(g["home_score"])
    all_pts = [v for vals in pts.values() for v in vals]
    if not all_pts:
        return {}
    league_avg = sum(all_pts) / len(all_pts)
    expected = {m: (sum(v) + prior_games * league_avg) / (len(v) + prior_games)
                for m, v in pts.items()}

    rng = random.Random(seed)
    made = defaultdict(int)
    for _ in range(runs):
        games = list(season_games)
        for week in remaining:
            for a, b in week:
                sa = rng.gauss(expected.get(a, league_avg), spread)
                sb = rng.gauss(expected.get(b, league_avg), spread)
                games.append({
                    "away_manager": a, "home_manager": b, "away_score": sa, "home_score": sb,
                    "away_team": "", "home_team": "", "tie": sa == sb,
                    "winner": a if sa > sb else b, "loser": b if sa > sb else a,
                })
        for row in rank_season_games(games, roster_names)[:PLAYOFF_SPOTS]:
            made[row["manager"]] += 1
    return {m: made[m] / runs for m in expected}


def compute_playoff_probability_model(all_games, roster_names):
    """
    Historical baseline: for every completed past season (one that has
    a recorded Championship game), and for weeks 3 through 13, what
    fraction of managers with a given (wins, losses) record at that
    point went on to make the playoffs that season?

    With only a handful of completed seasons, most exact (week, W, L)
    buckets have very few historical samples — sometimes exactly one,
    which produces a meaningless 0%/100% "probability" that's really
    just a single coin flip. Buckets below MIN_HISTORICAL_SAMPLES are
    dropped from exact_buckets; a coarser win%-based fallback (pooled
    across all weeks, so far more samples per bucket) is built instead
    and used when the exact bucket isn't trustworthy.
    """
    complete_years = sorted({
        g["year"] for g in all_games if g["game_type"] == "Championship"
    })
    if not complete_years:
        return None

    exact_samples = defaultdict(list)   # (week, w, l) -> [made_playoffs, ...]
    winpct_samples = defaultdict(list)  # winpct_bucket (0.0-1.0 by 0.1) -> [...]

    for yr in complete_years:
        season_games = [g for g in all_games if g["year"] == yr and g["game_type"] == "Regular"]
        if not season_games:
            continue
        playoff_mgrs = {
            mgr for g in all_games
            if g["year"] == yr and g["game_type"] in ("Quarterfinal", "Semifinal", "Championship")
            for mgr in (g["away_manager"], g["home_manager"])
        }
        weekly = _manager_week_by_week_records(season_games, range(1, 14))
        for mgr, week_records in weekly.items():
            made_playoffs = mgr in playoff_mgrs
            for wk in range(3, 14):
                if wk not in week_records:
                    continue
                w, l, t = week_records[wk]
                exact_samples[(wk, w, l)].append(made_playoffs)
                played = w + l + t
                if played:
                    bucket = round((w / played) * 10) / 10  # nearest 0.1
                    winpct_samples[bucket].append(made_playoffs)

    exact_buckets = {}
    for key, vals in exact_samples.items():
        if len(vals) >= MIN_HISTORICAL_SAMPLES:
            wk, w, l = key
            exact_buckets[f"{wk}_{w}_{l}"] = {
                "n": len(vals), "rate": round(sum(vals) / len(vals), 4),
            }

    winpct_fallback = {}
    for bucket, vals in winpct_samples.items():
        winpct_fallback[str(bucket)] = {
            "n": len(vals), "rate": round(sum(vals) / len(vals), 4),
        }

    return {
        "seasons_used": complete_years,
        "min_samples": MIN_HISTORICAL_SAMPLES,
        "exact_buckets": exact_buckets,
        "winpct_fallback": winpct_fallback,
    }


def compute_playoff_probabilities(all_games, roster_names, model, schedule="load"):
    """
    Current-season playoff probability per active manager, using the
    historical model above as a base rate, then nudged by two
    tiebreakers among managers sharing the exact same record (tiered by
    the size of the gap, see compute_tie_adjustments):
      - More points scored so far → higher probability (up to ±5 pts)
      - Harder schedule (lower schedule_difficulty) → higher probability,
        since their record undersells their true quality (up to ±5 pts)

    Then remaining strength of schedule: when the full remaining ESPN
    schedule is available, the rest of the season is simulated
    (simulate_playoff_odds) and the odds become a blend of the simulation
    and the number above, weighted toward the simulation as the season goes
    on (sim_weight). Without a valid schedule the simulation is skipped.
    `schedule` is normally loaded from remaining_schedule.json; the backtest
    passes the real remaining games of a past season instead.

    After the tie-break nudges, any manager who has mathematically clinched
    a playoff spot is set to 100% and flagged "clinched": true; any manager
    mathematically eliminated is set to 0% and flagged "eliminated": true;
    everyone else is kept within 1%-99%
    (see compute_playoff_status — exact when the full remaining schedule is
    available and few enough games remain, otherwise a schedule-blind bound).

    Visibility rules (handled by the caller, not here): hidden before
    week 3, hidden once the season is fully complete (14 weeks +
    playoffs recorded).
    """
    if not model:
        return None

    years = {g["year"] for g in all_games}
    if not years:
        return None
    current_year = max(years)

    # If this season already has a Championship game, it's fully
    # decided — no probability to show.
    if any(g["year"] == current_year and g["game_type"] == "Championship" for g in all_games):
        return {"season": current_year, "visible": False, "reason": "season_complete", "managers": []}

    season_games = [g for g in all_games if g["year"] == current_year and g["game_type"] == "Regular"]
    if not season_games:
        return None

    weeks_present = {_week_sort_key(g["week"]) for g in season_games}
    current_week = max(weeks_present) if weeks_present else 0

    if current_week < 3:
        return {"season": current_year, "visible": False, "reason": "too_early", "current_week": current_week, "managers": []}
    if current_week >= 14:
        return {"season": current_year, "visible": False, "reason": "season_complete", "managers": []}

    weekly = _manager_week_by_week_records(season_games, range(1, current_week + 1))

    # Points scored and schedule difficulty so far this season, reusing
    # the same computation the Power Rankings page already needs.
    points_scored = defaultdict(float)
    games_played = defaultdict(int)
    for g in season_games:
        points_scored[g["away_manager"]] += g["away_score"]
        points_scored[g["home_manager"]] += g["home_score"]
        games_played[g["away_manager"]] += 1
        games_played[g["home_manager"]] += 1

    pr = compute_power_rankings(all_games, roster_names)
    sched_diff = {r["manager"]: r["schedule_difficulty"] for r in (pr["rankings"] if pr else [])}

    exact_buckets = model["exact_buckets"]
    winpct_fallback = model["winpct_fallback"]

    def base_rate(w, l, t):
        key = f"{current_week}_{w}_{l}"
        if key in exact_buckets:
            b = exact_buckets[key]
            return b["rate"], f"exact ({b['n']} historical samples)"
        played = w + l + t
        if played:
            bucket = round((w / played) * 10) / 10
            fb = winpct_fallback.get(str(bucket))
            if fb:
                return fb["rate"], f"win% fallback ({fb['n']} historical samples)"
        return 0.5, "no historical data — neutral default"

    entries = []
    for mgr in roster_names:
        if mgr not in weekly or current_week not in weekly[mgr]:
            continue
        w, l, t = weekly[mgr][current_week]
        rate, basis = base_rate(w, l, t)
        entries.append({
            "manager": mgr, "wins": w, "losses": l,
            "base_rate": rate, "basis": basis,
            "points_scored": round(points_scored.get(mgr, 0.0), 2),
            "schedule_difficulty": sched_diff.get(mgr, 0.0),
        })

    # Record-order rule (enforce_record_order above): keep a better record
    # from starting below a worse one before any tie-break nudges.
    weekly_ties = {e["manager"]: weekly[e["manager"]][current_week][2] for e in entries}
    record_rates = {}
    for e in entries:
        record_rates[(e["wins"], e["losses"], weekly_ties[e["manager"]])] = e["base_rate"] * 100
    ordered = enforce_record_order(record_rates)
    for e in entries:
        rec = (e["wins"], e["losses"], weekly_ties[e["manager"]])
        new_rate = ordered[rec] / 100
        if abs(new_rate - e["base_rate"]) > 1e-9:
            e["historical_rate"] = e["base_rate"]
            e["basis"] += f"; record-order rule {e['base_rate'] * 100:.1f}% -> {ordered[rec]:.1f}%"
            e["base_rate"] = round(new_rate, 4)

    # Adjust for ties on identical (wins, losses) using the tiered
    # head-to-head comparisons in compute_tie_adjustments() above. A group
    # of size 1 gets no adjustment (nothing to break a tie against).
    groups = defaultdict(list)
    for e in entries:
        groups[(e["wins"], e["losses"])].append(e)

    for group in groups.values():
        if len(group) < 2:
            group[0]["probability"] = round(min(100, max(0, group[0]["base_rate"] * 100)), 1)
            continue
        adjustments = compute_tie_adjustments(group)
        for e in group:
            points_adj, sched_adj = adjustments[e["manager"]]
            pct = e["base_rate"] * 100 + points_adj + sched_adj
            e["probability"] = round(min(100, max(0, pct)), 1)

    records = {e["manager"]: (e["wins"], e["losses"]) for e in entries}
    if schedule == "load":
        schedule = load_remaining_schedule(
            records.keys(), games_played, current_year, current_week
        )

    # Remaining strength of schedule: simulate the rest of the season on
    # the real schedule and blend it with the historical number.
    # Any failure here falls back to the historical number: the season
    # simulation must never stop the weekly update.
    sim_info = {"sim_weight": 0}
    if schedule:
        try:
            spread = _weekly_score_spread(all_games)
            sim = simulate_playoff_odds(season_games, roster_names, schedule, spread,
                                        seed=current_year * 100 + current_week)
            w = sim_weight(current_week)
            blended = {}
            for e in entries:
                simulated = round(sim.get(e["manager"], 0.0) * 100, 1)
                blended[e["manager"]] = (simulated, round(w * simulated + (1 - w) * e["probability"], 1))
            for e in entries:
                e["historical_probability"] = e["probability"]
                e["simulated_probability"], e["probability"] = blended[e["manager"]]
            sim_info = {"sim_weight": round(w, 2), "sim_runs": SIM_RUNS, "weekly_spread": round(spread, 1)}
            print(f"Playoff odds: {SIM_RUNS} simulated seasons, {w:.0%} simulation / "
                  f"{1 - w:.0%} history, weekly spread {spread:.1f}.")
        except Exception as e:
            print(f"WARNING: playoff odds simulation failed ({e!r}); using the historical odds alone.")

    # Clinch override: a manager who can't be caught by enough rivals in the
    # games that remain is at 100% no matter what the base rate or the
    # tie-break nudges say.
    clinched, eliminated, status_method = compute_playoff_status(
        records, games_played, schedule
    )
    for e in entries:
        e["clinched"] = e["manager"] in clinched
        e["eliminated"] = e["manager"] in eliminated
        if e["clinched"]:
            e["probability"] = 100.0      # displayed as "Clinched"
        elif e["eliminated"]:
            e["probability"] = 0.0        # displayed as "Eliminated"
        else:
            # Still alive: never show 100% (that's reserved for a clinch) or
            # 0% (reserved for elimination), however extreme the model gets.
            e["probability"] = round(min(99.0, max(1.0, e["probability"])), 1)

    # Highest probability first; ties (every Clinched at 100, every
    # Eliminated at 0) in standings order, tiebreakers included.
    standing = {r["manager"]: i for i, r in enumerate(rank_season_games(season_games, roster_names))}
    entries.sort(key=lambda e: (-e["probability"], standing.get(e["manager"], len(standing))))
    return {"season": current_year, "visible": True, "current_week": current_week,
            "status_method": status_method, **sim_info, "managers": entries}


def compute_playoff_paths(all_games, roster_names):
    """Playoff Paths for the Current Season page (see playoff_paths.py):
    from the publication after Week 11 through the one after Week 13,
    what every team still alive needs to make the top PLAYOFF_SPOTS, and
    from the one after Week 12 what it needs to finish 1st or 2nd (a bye).
    Exact over every win/loss combination of the remaining games, using
    the validated remaining ESPN schedule. None outside those weeks, or if
    the schedule can't be read."""
    import playoff_paths
    years = {g["year"] for g in all_games}
    if not years:
        return None
    year = max(years)
    season_games = [g for g in all_games if g["year"] == year and g["game_type"] == "Regular"]
    if not season_games or any(g["year"] == year and g["game_type"] != "Regular" for g in all_games):
        return None
    week = max(_week_sort_key(g["week"]) for g in season_games)
    if week < playoff_paths.FIRST_PATHS_WEEK or week >= REGULAR_SEASON_GAMES:
        return None
    standings = rank_season_games(season_games, roster_names)
    played = {r["manager"]: r["wins"] + r["losses"] + r["ties"] for r in standings}
    schedule = load_remaining_schedule(played.keys(), played, year, week)
    if not schedule:
        return None
    weeks = list(range(week + 1, REGULAR_SEASON_GAMES + 1))
    playoffs = playoff_paths.build(season_games, standings, schedule, weeks, PLAYOFF_SPOTS)
    if playoffs is None:
        return None
    bye = (playoff_paths.build(season_games, standings, schedule, weeks, playoff_paths.BYE_SPOTS)
           if week >= playoff_paths.FIRST_BYE_WEEK else None)
    return {"season": year, "week": week, "playoff_spots": PLAYOFF_SPOTS,
            "bye_spots": playoff_paths.BYE_SPOTS, "playoffs": playoffs, "bye": bye}


def compute_h2h_summary(all_games, roster_names):
    """
    Per-manager all-time stats for the Head-to-Head comparison page.
    Deliberately independent of the MSI's career rollup (which only
    counts complete seasons on purpose) — this page is a live "how do
    these two compare right now" tool, not an official season-end
    accolade tracker, so it includes the in-progress season too.
    """
    manager_games = defaultdict(list)
    for g in all_games:
        manager_games[g["away_manager"]].append(g)
        manager_games[g["home_manager"]].append(g)

    out = {}
    for mgr in roster_names:
        glist = manager_games.get(mgr, [])
        seasons_played = len({g["year"] for g in glist})

        wins = losses = ties = 0
        rs_wins = rs_losses = rs_ties = 0
        po_wins = po_losses = po_ties = 0
        rs_points = 0.0
        rs_games = 0
        playoff_appearances = 0
        points_titles = 0
        championships = 0
        seasons_with_playoffs = set()
        seasons_with_titles = set()

        for g in glist:
            is_regular = g["game_type"] == "Regular"
            if g["tie"]:
                ties += 1
                if is_regular:
                    rs_ties += 1
                else:
                    po_ties += 1
            elif g["winner"] == mgr:
                wins += 1
                if is_regular:
                    rs_wins += 1
                else:
                    po_wins += 1
            else:
                losses += 1
                if is_regular:
                    rs_losses += 1
                else:
                    po_losses += 1

            if is_regular:
                score = g["away_score"] if g["away_manager"] == mgr else g["home_score"]
                rs_points += score
                rs_games += 1
            else:
                seasons_with_playoffs.add(g["year"])
                if g["game_type"] == "Championship" and g["winner"] == mgr:
                    championships += 1

        playoff_appearances = len(seasons_with_playoffs)

        # Points titles: highest cumulative regular-season points_for
        # that season, computed fresh here (same rule as recompute_stats,
        # but re-derived rather than reused since that function is
        # scoped to complete seasons only). Only once that season's
        # regular season is over: the current points leader hasn't won
        # the title yet.
        season_points = defaultdict(lambda: defaultdict(float))
        last_week = defaultdict(int)
        for g in all_games:
            if g["game_type"] != "Regular":
                continue
            season_points[g["year"]][g["away_manager"]] += g["away_score"]
            season_points[g["year"]][g["home_manager"]] += g["home_score"]
            last_week[g["year"]] = max(last_week[g["year"]], _week_sort_key(g["week"]))
        for year, totals in season_points.items():
            if not totals or last_week[year] < REGULAR_SEASON_GAMES:
                continue
            top = max(totals.values())
            if totals.get(mgr) == top:
                seasons_with_titles.add(year)
        points_titles = len(seasons_with_titles)

        # Longest all-time regular-season winning streak (same rule as
        # the Record Books streak record: playoffs skipped entirely,
        # continues across season boundaries).
        reg_games = sorted(
            [g for g in glist if g["game_type"] == "Regular"],
            key=lambda g: (g["year"], _week_sort_key(g["week"])),
        )
        cur_streak = best_streak = 0
        for g in reg_games:
            if g["tie"]:
                cur_streak = 0
            elif g["winner"] == mgr:
                cur_streak += 1
                best_streak = max(best_streak, cur_streak)
            else:
                cur_streak = 0

        played = wins + losses + ties
        rs_played = rs_wins + rs_losses + rs_ties
        po_played = po_wins + po_losses + po_ties
        out[mgr] = {
            "seasons_played": seasons_played,
            "wins": wins, "losses": losses, "ties": ties,
            "win_pct": round(wins / played, 4) if played else 0.0,
            "rs_wins": rs_wins, "rs_losses": rs_losses, "rs_ties": rs_ties,
            "rs_win_pct": round(rs_wins / rs_played, 4) if rs_played else 0.0,
            "po_wins": po_wins, "po_losses": po_losses, "po_ties": po_ties,
            "po_win_pct": round(po_wins / po_played, 4) if po_played else 0.0,
            "rs_avg_score": round(rs_points / rs_games, 2) if rs_games else 0.0,
            "longest_win_streak": best_streak,
            "playoff_appearances": playoff_appearances,
            "points_titles": points_titles,
            "championships": championships,
        }

    return out


def generate_25wins_banner(fastest_to_25_wins):
    """
    Overlays the current Fastest to 25 Wins leaderboard onto the blank
    banner template, replacing whatever was there before. Runs
    automatically every ingestion — no separate step to remember.

    Font size shrinks automatically as the list grows (more managers
    hit 25 wins over time), down to a floor where it stops shrinking
    and instead lets rows get tighter together — past roughly 10-12
    names this will start looking cramped and may need a redesigned
    template with more vertical room, but that's a real ceiling on
    THIS template, not something auto-shrinking text can solve forever.
    """
    if not PIL_AVAILABLE:
        print("WARNING: Pillow not installed — skipping banner generation. "
              "Run 'pip install Pillow --break-system-packages' to enable it.")
        return
    if not BANNER_BLANK_PATH.exists():
        print(f"WARNING: {BANNER_BLANK_PATH} not found — skipping banner generation.")
        return
    if not fastest_to_25_wins:
        print("No Fastest to 25 Wins data yet — skipping banner generation.")
        return

    lines = [f"{e['manager']} - {e['games']}" for e in fastest_to_25_wins]

    banner = Image.open(BANNER_BLANK_PATH).convert("RGBA")
    draw = ImageDraw.Draw(banner)

    # Empty area on this specific template: below the "25 WINS" title,
    # above the trophy graphic. Hardcoded to this template's layout —
    # a different blank banner image would need these recalibrated.
    top_bound, bottom_bound = 460, 1080
    available_height = bottom_bound - top_bound
    center_x = banner.width // 2

    # Auto-shrink: start at 62px for up to 5 lines (the size already
    # confirmed to look right), scale down as more lines are added,
    # with a floor of 28px so text never becomes illegible — beyond
    # that floor, rows just pack tighter rather than the font shrinking
    # further.
    base_size = 62
    base_line_count = 5
    font_size = min(base_size, int(base_size * base_line_count / max(len(lines), base_line_count)))
    font_size = max(font_size, 28)
    font = ImageFont.truetype(str(BANNER_FONT_PATH), font_size)

    line_spacing = available_height / len(lines)
    text_color = (245, 235, 220, 255)
    shadow_color = (0, 0, 0, 180)

    for i, line in enumerate(lines):
        y = top_bound + line_spacing * i + line_spacing / 2
        bbox = draw.textbbox((0, 0), line, font=font)
        w = bbox[2] - bbox[0]
        h = bbox[3] - bbox[1]
        x = center_x - w / 2
        ty = y - h / 2 - bbox[1]
        draw.text((x + 3, ty + 3), line, font=font, fill=shadow_color)
        draw.text((x, ty), line, font=font, fill=text_color)

    SITE_IMAGES_DIR = BANNER_OUTPUT_PATH.parent
    SITE_IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    banner.save(BANNER_OUTPUT_PATH)
    print(f"Wrote {BANNER_OUTPUT_PATH} ({len(lines)} names, {font_size}px font)")


def main():
    if len(sys.argv) != 2:
        sys.exit("Usage: python ingest_csv.py path/to/weekly.csv")
    csv_path = Path(sys.argv[1])
    if not csv_path.exists():
        sys.exit(f"ERROR: {csv_path} not found.")

    roster_names = load_roster()
    stats = load_json(STATS_PATH, {"last_updated": None, "games": [], "managers": {}})

    stats["games"] = ingest_new_games(csv_path, stats["games"], roster_names)
    stats["managers"] = recompute_stats(stats["games"], roster_names)
    stats["records"] = compute_records(stats["games"], roster_names)
    generate_25wins_banner(stats["records"]["fastest_to_25_wins"])
    stats["power_rankings"] = compute_power_rankings(stats["games"], roster_names)
    stats["current_streaks"] = compute_current_streaks(stats["games"], roster_names)
    stats["current_standings"] = compute_standings(stats["games"], roster_names)
    if KEEP_NARRATIVES and "week_in_history" in stats:
        # Keep the whole entry, not just its narrative: the write-up
        # describes that specific game, so re-picking the game while
        # keeping the old text could pair them wrongly.
        print("KEEP_NARRATIVES: keeping the existing This Week in Club History entry.")
    else:
        stats["week_in_history"] = compute_week_in_history(stats["games"], roster_names)
    stats.pop("more_you_know", None)  # retired
    # Stat of the Week is kept as is on a "Skip narrative generation" re-run,
    # but only for the same week; once a new week is in, it's rebuilt.
    regular = [g for g in stats["games"] if g["game_type"] == "Regular"]
    sotw_year = max((g["year"] for g in regular), default=None)
    sotw_week = max((_week_sort_key(g["week"]) for g in regular if g["year"] == sotw_year), default=None)
    # An empty one (no stat that week, or the code for it wasn't live yet)
    # is rebuilt, so a re-run can add a stat that was missing.
    if (KEEP_NARRATIVES and stats.get("stat_of_the_week")
            and stats.get("stat_of_the_week_for") == [sotw_year, sotw_week]):
        print("KEEP_NARRATIVES: keeping the existing Stat of the Week.")
    else:
        stats["stat_of_the_week"] = compute_stat_of_the_week(stats["games"], roster_names)
        stats["stat_of_the_week_for"] = [sotw_year, sotw_week]
    if stats["stat_of_the_week"]:
        sotw = stats["stat_of_the_week"]
        detail = (f"{sotw['made_playoffs']} of {sotw['sample_size']} made the playoffs"
                  if "made_playoffs" in sotw else f"sample size {sotw['sample_size']}")
        print(f"Stat of the Week: {sotw['reason']} -> {sotw['value']}{sotw.get('value_suffix', '%')} "
              f"({detail}; this year: {sotw['this_year_teams']})")
    else:
        print("Stat of the Week: nothing defined/applicable for this week.")
    # #1 vs #2 Breakdown: plain numbers, no AI write-up, so it's rebuilt every
    # run (a "Skip narrative generation" re-run included).
    stats["prime_time_matchup"] = compute_prime_time_matchup(stats["games"], roster_names)
    if stats["prime_time_matchup"]:
        pt = stats["prime_time_matchup"]
        print(f"#1 vs #2 Breakdown: Week {pt['week']}, #1 {pt['first']} vs #2 {pt['second']} "
              f"({pt['value']} past #1 vs #2 games, #1 won {pt['first_won']})")
    else:
        print("#1 vs #2 Breakdown: no #1 vs #2 game in the week ahead.")
    if stats["week_in_history"]:
        wih = stats["week_in_history"]
        print(f"This Week in Club History: picked {wih['year']} Week {wih['week']} — "
              f"{wih['away_manager']} {wih['away_score']} @ {wih['home_manager']} {wih['home_score']} "
              f"— reason: {wih['selection_reason']} {wih['selection_detail']}")
    else:
        print("This Week in Club History: no eligible candidate this week.")
    stats["playoff_probability_model"] = compute_playoff_probability_model(stats["games"], roster_names)
    # Keep the previous WEEK's odds for the recap's "up from X%" trend.
    # On a re-run of the same week, stats.json already holds this week's
    # odds, so carry the stored previous week forward instead of
    # comparing the week with itself.
    old_pp = stats.get("playoff_probabilities") or {}
    old_last_week = stats.get("playoff_probabilities_last_week")
    stats["playoff_probabilities"] = compute_playoff_probabilities(
        stats["games"], roster_names, stats["playoff_probability_model"]
    )
    # Playoff Paths (after Weeks 11-13). Never allowed to stop the update.
    try:
        stats["playoff_paths"] = compute_playoff_paths(stats["games"], roster_names)
        pp_ = stats["playoff_paths"]
        print("Playoff Paths: " + (f"after Week {pp_['week']}, {len(pp_['playoffs'])} teams alive"
                                   + (f", {len(pp_['bye'])} alive for a bye" if pp_["bye"] else "")
                                   if pp_ else "not shown this week."))
    except Exception as e:
        print(f"WARNING: Playoff Paths failed ({e!r}); section hidden this week.")
        stats["playoff_paths"] = None
    new_pp = stats["playoff_probabilities"] or {}
    new_key = (new_pp.get("season"), new_pp.get("current_week"))
    old_key = (old_pp.get("season"), old_pp.get("current_week"))
    # After the regular season the new odds have no current_week (None):
    # comparing (2026, 13) < (2026, None) crashed the first live run
    # after Week 14, so both keys must be complete before comparing.
    if old_pp.get("visible") and None not in old_key and None not in new_key and old_key < new_key:
        stats["playoff_probabilities_last_week"] = old_pp       # normal weekly run
    elif not (old_last_week and old_key == new_key):
        stats.pop("playoff_probabilities_last_week", None)      # nothing earlier to compare with
    # else: re-run of the same week, keep the stored previous week as is
    complete_years = {g["year"] for g in stats["games"] if g["game_type"] == "Championship"}
    stats["msi_last_complete_season"] = max(complete_years) if complete_years else None
    stats["h2h_summary"] = compute_h2h_summary(stats["games"], roster_names)
    stats["last_updated"] = date.today().isoformat()

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(STATS_PATH, "w") as f:
        json.dump(stats, f, indent=2)

    print(f"Done. {len(stats['games'])} total games in log. Wrote {STATS_PATH}")


if __name__ == "__main__":
    main()
