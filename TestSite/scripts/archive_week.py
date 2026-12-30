#!/usr/bin/env python3
"""
Keeps a copy of stats.json for every week, for the week menu on the
Current Season page.

  data/weeks/<season>-<week>.json   that week's stats.json, as published
  data/weeks/index.json             [{key, season, week, label}], newest first

Weeks are 01-14, then 15 (quarterfinals), 16 (semifinals) and 17
(championship). The key is the last week with games in the file, so running
the update twice in a week keeps the later version.

Usage:
  python archive_week.py                       save the current stats.json
                                               ("Weekly stats update" does this)
  python archive_week.py --backfill <path>     rebuild this season's weeks from
                                               the git history of <path>, a
                                               stats.json path from the repo
                                               root (needs the full history).
                                               The last version published each
                                               week wins. Its trading card badges
                                               are worked out again with today's
                                               rules: Weeks 1-3 were published
                                               before badges existed and Weeks
                                               4-6 under older rules.
"""

import json
import subprocess
import sys
from pathlib import Path

from ingest_csv import load_roster
from player_cards import compute_player_cards

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
STATS_PATH = DATA_DIR / "stats.json"
WEEKS_DIR = DATA_DIR / "weeks"
REGULAR_SEASON_WEEKS = 14
PLAYOFF_LABELS = {15: "Quarterfinals", 16: "Semifinals", 17: "Championship"}


def week_number(week):
    w = str(week)
    return REGULAR_SEASON_WEEKS + int(w[1:]) if w.startswith("P") else int(w)


def latest_week(stats):
    """(season, week) of the newest games in a stats.json, or None."""
    return max(((int(g["year"]), week_number(g["week"])) for g in stats.get("games", [])), default=None)


def save(stats):
    season, week = latest_week(stats)
    WEEKS_DIR.mkdir(parents=True, exist_ok=True)
    key = f"{season}-{week:02d}"
    with open(WEEKS_DIR / f"{key}.json", "w") as f:
        json.dump(stats, f, separators=(",", ":"))
    return key


def write_index():
    entries = []
    for path in WEEKS_DIR.glob("[0-9]*-[0-9]*.json"):
        season, week = map(int, path.stem.split("-"))
        entries.append({"key": path.stem, "season": season, "week": week,
                        "label": PLAYOFF_LABELS.get(week, f"Week {week}")})
    entries.sort(key=lambda e: (e["season"], e["week"]), reverse=True)
    with open(WEEKS_DIR / "index.json", "w") as f:
        json.dump(entries, f, indent=1)
    return entries


def with_badges(stats, week, lineups, roster):
    """stats with its trading cards as they stood after `week`, for the
    page's "Week N Badges". Playoff weeks earn none and are left alone."""
    if week > REGULAR_SEASON_WEEKS:
        return stats
    seen = [e for e in lineups if week_number(e["week"]) <= week]
    return {**stats, "player_cards": compute_player_cards(stats["games"], seen, roster)}


def backfill(history_path):
    def git(*args):
        return subprocess.run(["git", *args], capture_output=True, text=True, check=True,
                              cwd=root).stdout
    root = None
    root = git("rev-parse", "--show-toplevel").strip()
    versions = []
    for sha in git("log", "--reverse", "--format=%H", "--", history_path).split():
        try:
            stats = json.loads(git("show", f"{sha}:{history_path}"))
        except (subprocess.CalledProcessError, ValueError):
            continue
        if latest_week(stats) and stats.get("weekly_recap"):
            versions.append((sha, stats))
    if not versions:
        sys.exit(f"ERROR: no usable versions of {history_path} in the git history.")
    this_season = latest_week(versions[-1][1])[0]
    chosen = {latest_week(s): (sha, s) for sha, s in versions if latest_week(s)[0] == this_season}
    # The lineups that belong to that stats.json, not this site's own copy.
    lineups = json.loads((Path(root) / history_path).with_name("player_lineups.json").read_text())
    roster = load_roster()
    for (_, week), (sha, stats) in sorted(chosen.items()):
        print(f"{save(with_badges(stats, week, lineups, roster))}: {sha[:7]}, published {stats.get('last_updated')}")


def main():
    if "--backfill" in sys.argv:
        backfill(sys.argv[sys.argv.index("--backfill") + 1])
    else:
        with open(STATS_PATH) as f:
            stats = json.load(f)
        if not latest_week(stats):
            print("No games yet; nothing to archive.")
            return
        print(f"Saved {save(stats)}.")
    print(f"{len(write_index())} weeks in the archive.")


if __name__ == "__main__":
    main()
