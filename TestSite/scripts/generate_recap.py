#!/usr/bin/env python3
"""
Generates the Current Season page's top section: two AI-written
narratives (Previous Weekend Recap, Game of the Week) plus six short
factual callouts. Designed to run as part of the same Tuesday
automation, right after ingest_csv.py.

NARRATIVES (AI-written):
  - "Previous Weekend Recap" — ALWAYS the closest-margin game of the
    most recently completed week. This is a fixed, deterministic pick
    (no AI judgment involved in WHICH game); the AI only writes the
    recap text.
  - "Game of the Week" — a preview of the most compelling UPCOMING
    matchup. There's no mechanical definition of "compelling" for a
    game that hasn't happened, so the AI both PICKS the matchup (per
    recap_criteria.json) and writes about it. Which game gets featured
    is a judgment call each week, not a fixed formula.

CALLOUTS (plain templated facts, no AI call — "just facts and numbers"
per how these were scoped):
  - Result of last week's featured Game of the Week pick
  - Any brand-new record set this week (Record Books / Rafters)
  - Current longest active winning streak
  - Current longest active losing streak
  - Biggest margin of victory this week
  - Highest-scoring individual player this week (needs player_lineups.json)
  - Lowest-scoring team this week

Designed to fail SOFTLY throughout: if any single piece can't be
computed (no data yet, an API error), that piece is just omitted
rather than blocking everything else. A missing callout is a minor
loss; failing the whole weekly pipeline over it is not a reasonable
trade.

Requires ANTHROPIC_API_KEY as an environment variable (set from a
GitHub Secret in the automated workflow).
"""

import json
import os
import random
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

SCRIPT_DIR = Path(__file__).parent
DATA_DIR = SCRIPT_DIR.parent / "data"
STATS_PATH = DATA_DIR / os.environ.get("STATS_FILENAME", "stats.json")
STATS_SNAPSHOT_PATH = DATA_DIR / os.environ.get("STATS_SNAPSHOT_FILENAME", "stats_previous_run.json")
UPCOMING_MATCHUPS_PATH = DATA_DIR / os.environ.get("UPCOMING_MATCHUPS_FILENAME", "upcoming_matchups.json")
PLAYER_LINEUPS_PATH = DATA_DIR / os.environ.get("PLAYER_LINEUPS_FILENAME", "player_lineups.json")
RECAP_CRITERIA_PATH = SCRIPT_DIR / "recap_criteria.json"
MANAGER_LORE_PATH = SCRIPT_DIR / "manager_lore.json"
NARRATIVE_TONE_PATH = SCRIPT_DIR / "narrative_tone.txt"
# Added to the tone around Thanksgiving (see thanksgiving_phase): looking
# ahead to it before the holiday, looking back on it after.
THANKSGIVING_TONE_PATH = SCRIPT_DIR / "narrative_tone_thanksgiving.txt"
AFTER_THANKSGIVING_TONE_PATH = SCRIPT_DIR / "narrative_tone_after_thanksgiving.txt"

MODEL = "claude-sonnet-5"
API_URL = "https://api.anthropic.com/v1/messages"


# --- Config loading ---------------------------------------------------

def load_recap_criteria():
    """Edit recap_criteria.json directly to change selection criteria —
    no code changes needed, this file is re-read fresh every run."""
    if not RECAP_CRITERIA_PATH.exists():
        return {}
    with open(RECAP_CRITERIA_PATH) as f:
        return json.load(f)


def get_criteria_for_week(criteria, section, week):
    """Week-specific override if one exists for this section, else the
    section's default. `week` is an int; JSON keys are strings."""
    section_criteria = criteria.get(section, {})
    overrides = section_criteria.get("week_overrides", {})
    return overrides.get(str(week), section_criteria.get("default_criteria", ""))


def load_manager_lore():
    """Edit manager_lore.json directly to add or change material —
    no code changes needed."""
    if not MANAGER_LORE_PATH.exists():
        return {}
    with open(MANAGER_LORE_PATH) as f:
        return json.load(f)


LORE_ROTATION_STATE_PATH = SCRIPT_DIR / "lore_rotation_state.json"


def load_lore_rotation_state():
    """
    Bookkeeping for manager-lore rotation: for each manager with more than
    one lore fact, tracks a shuffled queue of fact indices not yet used
    this cycle, plus the index used last time (so a fresh reshuffle never
    repeats the same fact back-to-back). Missing or corrupt state is
    treated as empty — worst case, that manager's next pick is unweighted
    for one run, not a failure of the whole script.
    """
    if not LORE_ROTATION_STATE_PATH.exists():
        return {}
    try:
        with open(LORE_ROTATION_STATE_PATH) as f:
            return json.load(f)
    except (ValueError, OSError):
        return {}


def save_lore_rotation_state(state):
    with open(LORE_ROTATION_STATE_PATH, "w") as f:
        json.dump(state, f, indent=2)


# Facts already dealt out THIS run, keyed by manager -> list of up to 2
# facts. A manager can be looked up more than once in a single run — most
# commonly, once for last week's recap (Impact Game / Honorable Mention)
# and again for an upcoming-matchup preview (Game of the Week). Dealing 2
# distinct facts up front and cycling through them per-appearance means
# those write-ups don't all repeat the exact same line, while a single
# call (or a manager with only 1 fact total) still reads consistently.
_flavor_picks_this_run = {}

# How many times get_manager_flavor has been called for each manager THIS
# run — used to pick which of that manager's dealt facts to hand out this
# specific appearance (0, then 1, then wraps back to 0 if they somehow
# show up a 3rd time).
_flavor_call_count_this_run = {}

FACTS_PER_RUN = 2  # how many distinct facts to deal a manager per run, when they have that many


def pick_lore_facts(manager, facts, rotation_state, count=FACTS_PER_RUN):
    """
    Returns up to `count` DISTINCT facts for `manager` from their `facts`
    list (a plain list of strings, one per past lore submission) — or
    just the one fact they have, if that's all there is. Draws from the
    same rotating queue every week, so across runs every fact gets used
    before any repeat, and a fresh reshuffle never repeats the
    immediately-previous fact back-to-back. Mutates rotation_state in
    place — the caller persists it once, at the end of the run, via
    save_lore_rotation_state().
    """
    if manager in _flavor_picks_this_run:
        return _flavor_picks_this_run[manager]

    if len(facts) == 1:
        picks = [facts[0]]
        _flavor_picks_this_run[manager] = picks
        return picks

    want = min(count, len(facts))
    entry = rotation_state.setdefault(manager, {"queue": [], "last_used": None})
    picked_idx = []
    while len(picked_idx) < want:
        if not entry["queue"]:
            pool = list(range(len(facts)))
            random.shuffle(pool)
            if pool[0] == entry["last_used"]:
                # swap so a fresh reshuffle doesn't repeat the last pick
                swap_with = 1 if len(pool) > 1 else 0
                pool[0], pool[swap_with] = pool[swap_with], pool[0]
            entry["queue"] = pool
        idx = entry["queue"].pop(0)
        if idx in picked_idx:
            # can only happen right at an old-queue/new-queue reshuffle
            # boundary within one call — just draw again
            continue
        picked_idx.append(idx)
        entry["last_used"] = idx

    picks = [facts[i] for i in picked_idx]
    _flavor_picks_this_run[manager] = picks
    return picks


def thanksgiving_phase(today=None):
    """"ahead" from the Monday of Thanksgiving week through Thanksgiving
    Day (the fourth Thursday of November), "after" from the day after
    through the Sunday of the following week, otherwise None. By the date
    in Eastern time when the update runs: the Tuesday update before
    Thanksgiving looks ahead to it, the one after looks back on it."""
    from datetime import date, timedelta
    today = today or datetime.now(ZoneInfo("America/New_York")).date()
    nov1 = date(today.year, 11, 1)
    thanksgiving = nov1 + timedelta(days=(3 - nov1.weekday()) % 7 + 21)
    if thanksgiving - timedelta(days=3) <= today <= thanksgiving:
        return "ahead"
    if thanksgiving < today <= thanksgiving + timedelta(days=10):
        return "after"
    return None


def load_narrative_tone():
    """Edit narrative_tone.txt directly to change the voice/tone both
    narratives are written in — no code changes needed. Falls back to
    a plain, safe default if the file is ever missing, rather than
    failing the whole run over a style file. Around Thanksgiving,
    narrative_tone_thanksgiving.txt (before it) or
    narrative_tone_after_thanksgiving.txt (after it) is added to the end."""
    if not NARRATIVE_TONE_PATH.exists():
        tone = "Write in a clear, engaging tone appropriate for a fantasy football league website."
    else:
        tone = NARRATIVE_TONE_PATH.read_text().strip()
    phase = thanksgiving_phase()
    extra = {"ahead": THANKSGIVING_TONE_PATH, "after": AFTER_THANKSGIVING_TONE_PATH}.get(phase)
    if extra and extra.exists():
        print(f"Thanksgiving ({phase}): adding {extra.name} to the narrative tone.")
        tone += "\n\n" + extra.read_text().strip()
    return tone


def get_manager_flavor(manager, stats, lore, rotation_state):
    """Real, verified career facts for one manager — actual roast
    material, not invented. Blends two sources deliberately, because
    different stat types have different correct answers mid-season:

    - seasons_played, career_championships, career_playoff_appearances
      come from stats["managers"][manager]["career"], which ONLY
      counts complete seasons (has a recorded Championship game).
      These are binary season-end outcomes — "made the playoffs" or
      "won it" literally isn't knowable until a season concludes, so
      counting the in-progress season here would either be undefined
      or silently wrong. This is also what keeps a manager with 1
      complete season from being mislabeled a "rookie" when they're
      actually partway through their 2nd (or later) season.

    - career_win_pct comes from h2h_summary instead, which DOES
      include the in-progress season. A win-loss record is always a
      valid, meaningful number mid-season — "leave this season's
      games out of his win percentage" would make the number stale
      and wrong, not more careful. So this one field intentionally
      uses the "live" source while the others use the "frozen" one.

    Career playoff appearances and championships are only included
    once a manager has at least 3 COMPLETE seasons — anything less
    isn't a real sample, and "zero career championships" is a
    meaningless dig at someone still early in their career. This
    threshold does NOT apply to career_win_pct, since a win
    percentage is meaningful at any sample size (it's just a
    fraction), unlike a countable "zero" that implies failure."""
    MIN_SEASONS_FOR_CAREER_ROAST = 3

    flavor = {}
    career = stats.get("managers", {}).get(manager, {}).get("career", {})
    seasons_played = career.get("seasons_played", 0)
    flavor["complete_seasons_played"] = seasons_played
    if seasons_played >= MIN_SEASONS_FOR_CAREER_ROAST:
        flavor["career_playoff_appearances"] = career.get("playoff_appearances")
        flavor["career_championships"] = career.get("championships")

    h2h = stats.get("h2h_summary", {}).get(manager, {})
    if h2h.get("rs_win_pct") is not None:
        flavor["career_win_pct"] = h2h["rs_win_pct"]

    facts = lore.get(manager)
    if isinstance(facts, str):  # defensive: tolerate an old-format single string
        facts = [facts] if facts else None
    if facts:
        picks = pick_lore_facts(manager, facts, rotation_state)
        appearance = _flavor_call_count_this_run.get(manager, 0)
        flavor["background_note"] = picks[appearance % len(picks)]
        _flavor_call_count_this_run[manager] = appearance + 1
    return flavor


def get_playoff_probability_trend(manager, old_stats, new_stats):
    """This manager's playoff probability last week vs. this week —
    the ONLY acceptable way to reference playoff chances in a
    narrative (never a vague qualitative claim). Returns None unless
    the "previous" snapshot is verifiably from an earlier week than
    the current one — without this check, two test runs that aren't
    genuinely sequential (e.g. the same cutoff week run twice) would
    silently report a manager's probability as "unchanged" just
    because it's literally the same computation compared to itself,
    not a real week-over-week trend."""
    # ingest_csv.py keeps the previous week's odds in stats.json, which
    # survives a re-run of the same week; the before-this-run snapshot
    # (old_stats) is only a fallback for data written before that.
    new_pp = (new_stats or {}).get("playoff_probabilities")
    old_pp = ((new_stats or {}).get("playoff_probabilities_last_week")
              or (old_stats or {}).get("playoff_probabilities"))
    if not old_pp or not new_pp or not old_pp.get("visible") or not new_pp.get("visible"):
        return None

    old_season, old_week = old_pp.get("season"), old_pp.get("current_week")
    new_season, new_week = new_pp.get("season"), new_pp.get("current_week")
    if old_season is None or new_season is None or old_week is None or new_week is None:
        return None
    if old_season != new_season or old_week != new_week - 1:
        # Not genuinely the previous week — same week, later, or a
        # skipped week. Reporting a trend here would be misleading.
        return None
    if bool(old_pp.get("sim_weight")) != bool(new_pp.get("sim_weight")):
        # One week used the season simulation and the other didn't (the
        # week it was introduced, or a week the remaining schedule
        # couldn't be read): the change is the method, not the team.
        return None

    def lookup(pp):
        for row in pp.get("managers", []):
            if row["manager"] == manager:
                return row["probability"]
        return None

    previous = lookup(old_pp)
    current = lookup(new_pp)
    if previous is None and current is None:
        return None
    return {"previous_week_pct": previous, "current_week_pct": current}


# --- Claude API ---------------------------------------------------------

# The AI correcting itself in the published text ("3-3 nope, wait, that
# stays tied 3-3"). Never allowed on the page.
_THINKING_ALOUD = re.compile(
    r"\bnope\b|(?:^|[.,;:!?\u2014-]\s*)wait[,.!\u2014]|\bscratch that\b|\bcorrection\b"
    r"|\bon second thought\b|\bor rather\b|\blet me (?:re)?(?:check|think|recount)\b"
    r"|\bhmm+\b|\bI mean,|\bactually, no\b|\bno, wait\b",
    re.IGNORECASE)


_SCORE_PAIR = re.compile(r"(?<![\d.,])(\d{1,3}\.\d{1,2})(\s*(?:to|-|\u2013|\u2014)\s*)(\d{1,3}\.\d{1,2})(?![\d.])")


def high_score_first(text):
    """'72.60 to 117.76' -> '117.76 to 72.60': scores always read high first."""
    def swap(m):
        a, sep, b = m.group(1), m.group(2), m.group(3)
        return f"{b}{sep}{a}" if float(a) < float(b) else m.group(0)
    return _SCORE_PAIR.sub(swap, text) if text else text


def thinking_aloud(text):
    """The phrase if the text has the AI second-guessing itself, else None."""
    m = _THINKING_ALOUD.search(text or "")
    return m.group(0).strip() if m else None


def call_claude(system_prompt, user_prompt, max_tokens=12000):
    """One AI write-up. A draft that corrects itself out loud is rewritten
    (up to two more tries); if every try does, nothing is published."""
    prompt = user_prompt
    for attempt in range(3):
        text = _call_claude_once(system_prompt, prompt, max_tokens)
        slip = thinking_aloud(text)
        if not slip:
            return high_score_first(text)
        print(f"  AI draft corrected itself out loud ({slip!r}); rewriting.")
        prompt = (user_prompt + "\n\nYour previous draft corrected itself mid-sentence "
                  f"({slip!r}). Decide every fact before you write, using the facts exactly "
                  "as given, and write only the finished text: no second-guessing, no "
                  "'wait', no corrections.")
    raise RuntimeError(f"AI kept correcting itself out loud ({slip!r}); nothing published.")


# If the model spends the whole token cap thinking it returns no text
# (TEST run 2026 Week 14: the Impact Game came back empty with
# stop_reason='max_tokens'). First retry: same full thinking, much more
# room. Only if that also runs dry does it think less (last resort).
THINKING_RETRIES = [(32000, None), (32000, "medium")]


def _call_claude_once(system_prompt, user_prompt, max_tokens=12000):
    tries = [(max_tokens, None)] + THINKING_RETRIES
    for i, (cap, effort) in enumerate(tries):
        data = _post_claude(system_prompt, user_prompt, cap, effort)
        text = "".join(b["text"] for b in data["content"] if b["type"] == "text").strip()
        if text:
            return text
        stop_reason = data.get("stop_reason")
        if stop_reason == "max_tokens" and i + 1 < len(tries):
            nxt = tries[i + 1]
            print(f"  AI used its whole token cap thinking and wrote nothing; "
                  f"retrying with effort={nxt[1]!r}, max_tokens={nxt[0]}.")
            continue
        # Surface the actual API response so the real cause is visible in
        # the Action log instead of quietly saving an empty string.
        raise RuntimeError(
            f"Claude returned no usable text (stop_reason={stop_reason!r}). "
            f"Full response: {json.dumps(data)[:500]}"
        )


def _post_claude(system_prompt, user_prompt, max_tokens, effort=None):
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY not set")
    body = {
        "model": MODEL,
        "max_tokens": max_tokens,
        "system": system_prompt,
        "messages": [{"role": "user", "content": user_prompt}],
    }
    if effort:
        body["output_config"] = {"effort": effort}
    resp = requests.post(
        API_URL,
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json=body,
        timeout=600,
    )
    resp.raise_for_status()
    return resp.json()


# --- Shared helpers -------------------------------------------------------

def week_num(w):
    return int(w) if str(w).isdigit() else 0


def find_last_season_playoff_meeting(manager_a, manager_b, all_games):
    """Did these two managers meet in a PLAYOFF game (Quarterfinal,
    Semifinal, or Championship) during the most recently COMPLETED
    season? Returns a dict with the details if so, else None. This is
    specifically what several week-1/week-2 selection criteria need
    ("a rematch of a playoff game from last year") — the general
    h2h_record/all_time_meetings fields don't carry game_type or
    which season a meeting happened in, so this has to be computed
    separately."""
    complete_years = {g["year"] for g in all_games if g["game_type"] == "Championship"}
    if not complete_years:
        return None
    last_complete_year = max(complete_years)

    for g in all_games:
        if g["year"] != last_complete_year or g["game_type"] == "Regular":
            continue
        if {g["away_manager"], g["home_manager"]} != {manager_a, manager_b}:
            continue
        return {
            "year": last_complete_year, "round": g["game_type"],
            "winner": g["winner"], "loser": g["loser"],
            "winner_score": max(g["away_score"], g["home_score"]),
            "loser_score": min(g["away_score"], g["home_score"]),
        }
    return None


def get_unfiltered_championship_history(manager, stats):
    """UNFILTERED (no minimum-seasons gate) career championship and
    playoff appearance counts — deliberately different from
    get_manager_flavor(), which filters for narrative fairness
    (don't roast a newer manager over a small sample). Selection
    criteria like "clash between prior season champions" need the
    real, complete truth regardless of how many seasons a manager
    has played — filtering this for selection would hide a genuine
    past championship just because the manager is relatively new."""
    career = stats.get("managers", {}).get(manager, {}).get("career", {})
    return {
        "career_championships": career.get("championships", 0),
        "career_playoff_appearances": career.get("playoff_appearances", 0),
    }


def h2h_record(manager_a, manager_b, all_games):
    """Real head-to-head win-loss record between two managers, all
    games all-time (not just a meeting count)."""
    a_wins = b_wins = ties = 0
    for g in all_games:
        if {g["away_manager"], g["home_manager"]} != {manager_a, manager_b}:
            continue
        if g["tie"]:
            ties += 1
        elif g["winner"] == manager_a:
            a_wins += 1
        else:
            b_wins += 1
    return a_wins, b_wins, ties


def h2h_text(manager_a, manager_b, all_games):
    """The all-time series, ties included so the numbers add up to
    all_time_meetings: 'A leads 2-1', or W-L-T when there's been a tie
    ('A leads 2-1-1', 'series tied 1-1-1'). None if they've never met."""
    a, b, ties = h2h_record(manager_a, manager_b, all_games)
    if not (a or b or ties):
        return None
    tie_part = f"-{ties}" if ties else ""
    if a > b:
        return f"{manager_a} leads {a}-{b}{tie_part}"
    if b > a:
        return f"{manager_b} leads {b}-{a}{tie_part}"
    return f"series tied {a}-{b}{tie_part}"


def series_story(g, all_games):
    """One finished sentence on what this game did to the all-time series,
    from the winner's side, so the write-up can't flip who led (a TEST
    recap had the leader 'trailing 4-3 going in'). None for a tie."""
    if g.get("tie") or not g.get("winner"):
        return None
    w, l = g["winner"], g["loser"]
    before = [x for x in all_games if x is not g]
    bw, bl, bt = h2h_record(w, l, before)
    aw, al, at = h2h_record(w, l, all_games)
    t = f"-{at}" if at else ""
    if not (bw or bl or bt):
        return f"{w} won their first-ever meeting with {l}."
    if bw > bl:
        return f"{w} extended an all-time series lead over {l} to {aw}-{al}{t}."
    if bw == bl:
        return f"{w} took a {aw}-{al}{t} lead in the all-time series with {l}."
    if aw == al:
        return f"{w} tied the all-time series with {l} at {aw}-{al}{t}."
    return f"{w} cut {l}'s all-time series lead to {al}-{aw}{t}."


def get_week_games(stats):
    """All of the most recently completed week's games, with H2H
    context for each."""
    games = stats.get("games", [])
    if not games:
        return None, None, None

    current_year = max(g["year"] for g in games)
    season_games = [g for g in games if g["year"] == current_year and g["game_type"] == "Regular"]
    if not season_games:
        return None, None, None

    latest_week = max(week_num(g["week"]) for g in season_games)
    week_games = [g for g in season_games if week_num(g["week"]) == latest_week]

    return [enrich_game(g, stats) for g in week_games], latest_week, current_year


def enrich_game(g, stats):
    """One game from the log with the H2H context every recap uses."""
    away, home = g["away_manager"], g["home_manager"]
    h2h_games = [
        gg for gg in stats["games"]
        if {gg["away_manager"], gg["home_manager"]} == {away, home}
    ]
    return {
            "away_manager": away, "away_team": g["away_team"], "away_score": g["away_score"],
            "home_manager": home, "home_team": g["home_team"], "home_score": g["home_score"],
            "margin": round(g["score_diff"], 2),
            "all_time_meetings": len(h2h_games),
            "h2h_record": h2h_text(away, home, stats["games"]),
            # The same series going into this game. With only the after-game
            # record the AI argued with itself on the page ("nudging the
            # series to 3-3 nope, wait, that stays tied 3-3").
            "h2h_record_before_this_game": h2h_text(
                away, home, [gg for gg in stats["games"] if gg is not g]) or "they had never met",
            "series_story": series_story(g, stats["games"]),
    }


def standings_ranks(stats):
    """{manager: 1-indexed rank} in the current real W/L standings order."""
    ranks = {}
    if stats.get("current_standings"):
        for i, row in enumerate(stats["current_standings"]["standings"]):
            ranks[row["manager"]] = i + 1
    return ranks


def describe_rank(ranks, manager):
    rank = ranks.get(manager)
    return f"{manager} (#{rank})" if rank else f"{manager} (unranked)"


def find_honorable_mention(week_games, impact_game, stats, excluded_managers=None):
    """
    Picks the week's Honorable Mention game, distinct from the Impact
    Game (the closest margin overall) and from every manager already
    featured elsewhere this run (excluded_managers — Impact Game's two
    managers plus Game of the Week's two, so the three narrative
    sections cover six different managers, never a repeat). If
    excluding those leaves no candidates at all, falls back to
    considering every game again rather than showing nothing — a
    repeat manager beats no Honorable Mention.

    Selection order, per the site's actual rules:
      1. Among games where BOTH managers are ranked top-6 in the
         current standings (real win-loss rank, not power score),
         pick the closest margin. Multiple qualifying games ->
         closest margin wins.
      2. If no top-6-vs-top-6 game exists, fall back to whichever
         remaining game (excluding the Impact Game) had the next
         closest margin — but only if that margin is under 15 points.
      3. If nothing else was within 15 points either, pick the
         BIGGEST blowout instead. In that case, flag whether either
         team hit the real extremes (150+ or under 100) so the
         write-up knows to drill into that specific team, per the
         site's rule for this fallback tier.

    Returns (game, reason, blowout_detail) — reason is one of
    "top6_matchup", "next_closest_margin", "biggest_blowout";
    blowout_detail is only set for the blowout tier.
    """
    standings = standings_ranks(stats)

    def is_same_game(g):
        return ({g["away_manager"], g["home_manager"]}
                == {impact_game["away_manager"], impact_game["home_manager"]})

    candidates = [g for g in week_games if not is_same_game(g)]
    if excluded_managers:
        narrowed = [g for g in candidates
                   if g["away_manager"] not in excluded_managers
                   and g["home_manager"] not in excluded_managers]
        if narrowed:
            candidates = narrowed
        # else: excluding those managers left nothing — fall back to the
        # full candidate list rather than skip Honorable Mention entirely.
    if not candidates:
        return None, None, None

    TOP_N = 6
    top6_matchups = [
        g for g in candidates
        if standings.get(g["away_manager"], 99) <= TOP_N
        and standings.get(g["home_manager"], 99) <= TOP_N
    ]
    if top6_matchups:
        best = min(top6_matchups, key=lambda g: g["margin"])
        return best, "top6_matchup", None

    NARROW_MARGIN_THRESHOLD = 15
    next_closest = min(candidates, key=lambda g: g["margin"])
    if next_closest["margin"] < NARROW_MARGIN_THRESHOLD:
        return next_closest, "next_closest_margin", None

    # Nothing close at all this week — pick the biggest blowout and
    # flag whichever real extreme(s) it hit.
    biggest_blowout = max(candidates, key=lambda g: g["margin"])
    winner_score = max(biggest_blowout["away_score"], biggest_blowout["home_score"])
    loser_score = min(biggest_blowout["away_score"], biggest_blowout["home_score"])
    blowout_detail = {
        "winner_scored_150_plus": winner_score >= 150,
        "loser_scored_under_100": loser_score < 100,
    }
    return biggest_blowout, "biggest_blowout", blowout_detail


# --- Previous Weekend Recap (AI writes about a fixed, deterministic pick) --

def get_manager_lineup(year, week, manager):
    """This manager's full lineup (starters + bench) for a specific
    week, or None if not captured."""
    if not PLAYER_LINEUPS_PATH.exists():
        return None
    with open(PLAYER_LINEUPS_PATH) as f:
        lineups = json.load(f)
    for entry in lineups:
        if entry["year"] == str(year) and week_num(entry["week"]) == week_num(week) and entry["manager"] == manager:
            return entry["players"]
    return None


def top_and_bottom_starter(lineup):
    """(highest-scoring starter, lowest-scoring starter) from a lineup,
    or (None, None) if there are no starters recorded."""
    starters = [p for p in lineup if p.get("started")]
    if not starters:
        return None, None
    top = max(starters, key=lambda p: p["points"])
    bottom = min(starters, key=lambda p: p["points"])
    return top, bottom


# ESPN game_date values are UTC: Sunday Night Football reads as Monday
# 00:20 and Monday Night Football as Tuesday 00:15. Game days are
# decided in Eastern time, the same way player_cards.py does it.
EASTERN = ZoneInfo("America/New_York")


def eastern_kickoff(game_date):
    return datetime.fromisoformat(game_date).replace(tzinfo=timezone.utc).astimezone(EASTERN)


def game_day(game_date):
    """'Thursday', 'Sunday', 'Monday'... in Eastern time, or None."""
    return eastern_kickoff(game_date).strftime("%A") if game_date else None


def in_final_game(player, final_date_str, is_monday_night):
    """Did this starter play in the final game of the week? On a Monday
    night that's every Monday (Eastern) game, so a Monday doubleheader
    counts as one slate; otherwise it's the single latest kickoff."""
    gd = player.get("game_date")
    if not player.get("started") or not gd or not final_date_str:
        return False
    if is_monday_night:
        return eastern_kickoff(gd).date() == eastern_kickoff(final_date_str).date()
    return gd == final_date_str


def is_sunday_night(game_date):
    kickoff = eastern_kickoff(game_date)
    return kickoff.weekday() == 6 and kickoff.hour >= 19


def final_game_label(final_date_str, is_monday_night):
    """What to call the final game in a write-up."""
    return "Monday Night Football" if is_monday_night else "Sunday Night Football"


def find_final_game_date(away_lineup, home_lineup):
    """The last game of the week that counts for a comeback story: the
    LATEST kickoff among both teams' starters, but only if it is Monday
    Night Football or Sunday Night Football (Eastern time). If one team
    has a Monday player, Monday is the last game; if nobody does but
    someone has a Sunday night player, SNF is. If neither team started
    anyone in SNF or MNF, there is no "last game" and no comeback or
    final-game story at all. Returns (final_date_str, is_monday_night)
    or (None, False)."""
    if not away_lineup or not home_lineup:
        return None, False
    all_dates = [
        p.get("game_date") for p in away_lineup + home_lineup
        if p.get("started") and p.get("game_date")
    ]
    if not all_dates:
        return None, False
    final_date_str = max(all_dates)
    is_monday_night = eastern_kickoff(final_date_str).weekday() == 0  # Monday == 0
    if not is_monday_night and not is_sunday_night(final_date_str):
        return None, False  # last starter played Sunday afternoon or earlier
    return final_date_str, is_monday_night


def find_final_game_swing(away_lineup, home_lineup, away_final_score, home_final_score, final_date_str, is_monday_night):
    """
    Determines whether the outcome of this game was decided by the
    last game of the week. Compares each team's score with that final
    game's starters excluded against their actual final score — if
    the leader changes once those points are added back in, that's a
    real, verified comeback-or-collapse story, not speculation.

    Returns None if there's no real swing to report (the eventual
    winner was already leading before the final game too), or a dict
    describing what happened if there was one.
    """
    if not final_date_str:
        return None

    def score_before_final_game(lineup):
        return sum(
            p["points"] for p in lineup
            if p.get("started") and not in_final_game(p, final_date_str, is_monday_night)
        )

    def final_game_players(lineup):
        return [{"name": p["name"], "points": p["points"]} for p in lineup
                if in_final_game(p, final_date_str, is_monday_night)]

    away_before = score_before_final_game(away_lineup)
    home_before = score_before_final_game(home_lineup)

    leader_before = None
    if away_before != home_before:
        leader_before = "away" if away_before > home_before else "home"
    leader_after = "away" if away_final_score > home_final_score else (
        "home" if home_final_score > away_final_score else None)

    if leader_before is None or leader_after is None or leader_before == leader_after:
        return None  # no real swing — same leader throughout, or a tie somewhere

    return {
        "game_type": final_game_label(final_date_str, is_monday_night),
        "leader_before_final_game": leader_before,
        "final_winner": leader_after,
        "away_score_before_final_game": round(away_before, 2),
        "home_score_before_final_game": round(home_before, 2),
        # Every starter whose points came in that final game. The AI has
        # to credit the comeback to these players, never to someone who
        # played earlier (the Week 5 2026 recap gave it to a Sunday WR).
        "away_final_game_players": final_game_players(away_lineup),
        "home_final_game_players": final_game_players(home_lineup),
    }


def find_final_game_heroics_or_bust(losing_lineup, final_date_str, is_monday_night):
    """
    For the LOSING team's STARTERS who played in the last game of the
    week (usually MNF): flags any who scored 15+ points (genuinely
    good — just wasn't enough to save the game) or under 11 points
    (genuinely bad — helped seal the loss). Scores in between (11-15)
    aren't notable either way and don't get flagged. This is a
    different story than find_final_game_swing — that one only fires
    on an ACTUAL lead change; this one fires on the losing team's real
    starters having a notably good or bad final game even when the
    overall result never was in doubt.
    """
    if not losing_lineup or not final_date_str:
        return []

    GOOD_THRESHOLD = 15
    BAD_THRESHOLD = 11

    results = []
    for p in losing_lineup:
        if not in_final_game(p, final_date_str, is_monday_night):
            continue
        if p["points"] >= GOOD_THRESHOLD:
            results.append({"name": p["name"], "points": p["points"], "category": "good_but_not_enough"})
        elif p["points"] < BAD_THRESHOLD:
            results.append({"name": p["name"], "points": p["points"], "category": "bad_sealed_the_loss"})
    return results


def find_best_bench_swap(losing_lineup, points_needed):
    """
    Checks every (bench player, starter) pair for LEGAL eligibility
    (the bench player's real eligible_slots from ESPN must include the
    starter's actual slot — this is not guessed or hardcoded, it's the
    league's own real position rules, including whatever counts as
    FLEX-eligible here). Among all legal swaps, returns the single
    best one by point gain, and whether that gain alone would have
    closed the gap. Only ever considers ONE swap, not combinations —
    a "what if" story needs one clear swap, not a hypothetical full
    lineup optimization.
    """
    starters = [p for p in losing_lineup if p.get("started")]
    bench = [p for p in losing_lineup if not p.get("started")]
    if not starters or not bench:
        return None

    best = None
    for b in bench:
        eligible = b.get("eligible_slots", [])
        for s in starters:
            if s["slot"] not in eligible:
                continue  # not a legal swap under this league's real rules
            gain = b["points"] - s["points"]
            if best is None or gain > best["gain"]:
                best = {
                    "bench_player": b["name"], "bench_points": b["points"],
                    "starter_replaced": s["name"], "starter_points": s["points"],
                    "gain": round(gain, 2),
                }

    if best is None:
        return None
    best["would_have_won"] = best["gain"] >= points_needed
    return best


def build_game_narrative_context(game, week, year, stats, lore, old_stats, rotation_state):
    """Shared context-gathering for ANY single-game narrative (Impact
    Game, Honorable Mention, or any future one) — all the real,
    verified facts (H2H record, top/bottom scorer, bench swap, MNF
    swing, heroics-or-bust, career background, playoff probability
    trend, all-time smallest margin rank) computed once, in one
    place, so every narrative that needs them gets the exact same
    correct logic rather than a risky copy-paste of it.

    Returns (context, away, home, away_team, home_team, loser) —
    the caller adds its own instructions/system prompt on top."""
    away, home = game["away_manager"], game["home_manager"]
    away_score, home_score = game["away_score"], game["home_score"]

    context = dict(game)  # copy — don't mutate the caller's dict
    away_team, home_team = context.pop("away_team", None), context.pop("home_team", None)
    # The meeting number, worked out here so the AI never counts it itself
    # (it once wrote "third meeting" beside a 2-0 record).
    context["meeting_label"] = meeting_label(context.get("all_time_meetings", 0))

    # Does this game rank among the all-time smallest margins of
    # victory? Real, verified fact from the actual leaderboard — not
    # something left for the AI to judge or estimate itself.
    # Competition-style rank (LEAGUE_RULES §8): tied margins share a rank.
    smallest_margins = stats.get("records", {}).get("smallest_margins", [])
    for entry in smallest_margins:
        if (entry["year"] == year and week_num(entry["week"]) == week_num(week)
                and {entry["winner"], entry["loser"]} == {away, home}):
            context["all_time_smallest_margin_rank"] = 1 + sum(
                e["margin"] < entry["margin"] for e in smallest_margins)
            if sum(e["margin"] == entry["margin"] for e in smallest_margins) > 1:
                context["all_time_smallest_margin_tied"] = True
            break

    # Player-level context, if lineup data was captured for this week.
    # This is genuinely optional: if player_lineups.json doesn't have
    # this week yet, the recap still works fine without it.
    # Thresholds are hard rules, not prompt suggestions: a "big score"
    # under 15 isn't actually impressive, and a "pathetic score" over
    # 10 isn't actually bad — so those just don't get mentioned at all.
    HIGH_SCORE_THRESHOLD = 15
    LOW_SCORE_THRESHOLD = 10

    away_lineup = get_manager_lineup(year, week, away)
    home_lineup = get_manager_lineup(year, week, home)

    if away_lineup:
        top, bottom = top_and_bottom_starter(away_lineup)
        if top and top["points"] > HIGH_SCORE_THRESHOLD:
            context["away_top_scorer"] = {"name": top["name"], "points": top["points"],
                                         "played": game_day(top.get("game_date"))}
        if bottom and bottom["points"] < LOW_SCORE_THRESHOLD:
            context["away_bottom_scorer"] = {"name": bottom["name"], "points": bottom["points"],
                                            "played": game_day(bottom.get("game_date"))}
    if home_lineup:
        top, bottom = top_and_bottom_starter(home_lineup)
        if top and top["points"] > HIGH_SCORE_THRESHOLD:
            context["home_top_scorer"] = {"name": top["name"], "points": top["points"],
                                         "played": game_day(top.get("game_date"))}
        if bottom and bottom["points"] < LOW_SCORE_THRESHOLD:
            context["home_bottom_scorer"] = {"name": bottom["name"], "points": bottom["points"],
                                            "played": game_day(bottom.get("game_date"))}

    # Bench-swap analysis for the losing team only (a winning team has
    # no "what if" story — they already won).
    loser = None
    losing_lineup = None
    if away_score != home_score:
        loser = away if away_score < home_score else home
        losing_lineup = away_lineup if away_score < home_score else home_lineup
        margin = abs(away_score - home_score)
        if losing_lineup:
            swap = find_best_bench_swap(losing_lineup, margin)
            if swap and swap["would_have_won"]:
                context["bench_swap_that_would_have_won"] = swap

    # Did the final game of the week (usually MNF) flip the outcome?
    final_date_str, is_monday_night = find_final_game_date(away_lineup, home_lineup)
    swing = find_final_game_swing(away_lineup, home_lineup, away_score, home_score, final_date_str, is_monday_night)
    if swing:
        swing_display = dict(swing)
        swing_display["leader_before_final_game"] = away if swing["leader_before_final_game"] == "away" else home
        swing_display["final_winner"] = away if swing["final_winner"] == "away" else home
        swing_display["final_game_players"] = {
            away: swing_display.pop("away_final_game_players"),
            home: swing_display.pop("home_final_game_players"),
        }
        context["final_game_swing"] = swing_display

    # For the LOSING team's real starters who played the final game of
    # the week: did they have a notably good performance that still
    # wasn't enough, or a notably bad one that helped seal the loss?
    # Different from final_game_swing above — this fires even when the
    # result was never really in doubt.
    if losing_lineup:
        heroics_or_bust = find_final_game_heroics_or_bust(losing_lineup, final_date_str, is_monday_night)
        if heroics_or_bust:
            context["losing_team_final_game_players"] = heroics_or_bust
            context["final_game_type"] = final_game_label(final_date_str, is_monday_night)

    # Real, verified career context — this is the actual roast material.
    away_flavor = get_manager_flavor(away, stats, lore, rotation_state)
    home_flavor = get_manager_flavor(home, stats, lore, rotation_state)
    if away_flavor:
        context["away_manager_background"] = away_flavor
    if home_flavor:
        context["home_manager_background"] = home_flavor

    # Playoff probability trend — the ONLY acceptable way to mention
    # playoff chances (never a vague qualitative claim).
    away_pp = get_playoff_probability_trend(away, old_stats, stats)
    home_pp = get_playoff_probability_trend(home, old_stats, stats)
    if away_pp:
        context["away_season_playoff_probability_trend"] = away_pp
    if home_pp:
        context["home_season_playoff_probability_trend"] = home_pp

    return context, away, home, away_team, home_team, loser


def build_recap_prompt(closest_game, week, year, stats, lore, old_stats, tone, rotation_state, impact=None):
    context, away, home, away_team, home_team, loser = build_game_narrative_context(
        closest_game, week, year, stats, lore, old_stats, rotation_state
    )

    system = (
        "You write short fantasy football recap blurbs for a private "
        "league's website — a group of 40-something guys who have known "
        "each other for years and enjoy busting each other's chops.\n\n"
        f"{tone}\n\n"
        "The recap must be between 140 "
        "and 160 words — this is a hard requirement, not a suggestion. "
        "Use ONLY the facts given — never invent player names, stats, "
        "plays, or background details beyond what's provided. Do not use "
        "markdown formatting. Do NOT start with the manager names or a "
        "'ManagerA vs ManagerB:' prefix — that's shown separately on the "
        "page. Just start straight into the recap itself. EVERY field "
        "given is prefixed with either 'season_' or 'career_' to show "
        "its scope — whenever you state ANY number from a season_ or "
        "career_ field, you MUST include a matching word in the "
        "sentence itself ('this season', 'career', 'all-time', etc.) "
        "so a reader always knows which scope it's from — never state "
        "a number without that context. Whenever you "
        "state a player's point total, always write it as 'X points' or "
        "'X.X points' — never a bare number on its own. Whenever you "
        "state a percentage (playoff probability or anything else), "
        "always write it as 'X%' or 'X.X%' — never spell out 'percent' "
        "as a word. Win percentages (career_win_pct or any other "
        "win_pct field) are given as decimals (e.g. 0.6818) — always "
        "convert to a whole-number percentage rounded to ONE decimal and "
        "spell out the words, e.g. 'a 68.2 winning percentage' — never "
        "write the raw decimal or abbreviate to 'win pct'. Mention AT MOST "
        "one standout performance and ONE disappointing performance per "
        "team, and ONLY the specific players named in the top/bottom "
        "scorer fields given — never reference, name, or invent stats "
        "for any other player not explicitly provided. Frame any "
        "top/bottom scorer mention as a dramatic contrast in one "
        "sentence — the big performance overcoming, carrying, or "
        "outshining the weak one (or vice versa) — never as two flat, "
        "separate statements listing each player's score. Vary the "
        "verb and the adjective each time rather than reusing the same "
        "phrasing. EVERY player field is prefixed 'away_' or 'home_' — "
        "that prefix is the ONLY source of truth for which manager that "
        "player belongs to: away_top_scorer and away_bottom_scorer belong "
        f"to {away} ({away_team}), and home_top_scorer and home_bottom_scorer "
        f"belong to {home} ({home_team}). Before writing a sentence that "
        "names a player, re-check which prefix their field had and confirm "
        "you're crediting or blaming the correct manager — do NOT swap a "
        "player to the other manager's side, and do not guess a player's "
        "team from your own general knowledge of the NFL; the away_/home_ "
        "prefix is the only fact that matters here. If you mention "
        "playoff chances or probability for a manager, you MUST cite "
        "both their previous_week_pct and current_week_pct numbers from "
        "their season_playoff_probability_trend field if it's present — never "
        "make a vague qualitative claim about playoff odds without "
        "those two real numbers. If that field isn't present for a "
        "manager, don't speculate about their playoff chances at all, "
        "and never describe a change in them. If previous_week_pct "
        "equals current_week_pct, say it held steady."
    )
    intro = (
        f"Write a recap of the closest game of Week {week}, {year} — this "
        f"was the tightest matchup of the week by score margin:\n"
    )
    if impact:
        intro = (
            f"Write a recap of the Impact Game of Week {week}, {year}, the last "
            f"week of the regular season. It was chosen because its result "
            f"changed the playoff field and seeding more than any other game.\n"
            f"WHAT ACTUALLY HAPPENED (final): {impact.get('actual_result', '')}\n"
            f"WHAT THIS RESULT DID TO EACH PERSON (the only source for who moved "
            f"up, who moved down, who got in, who got knocked out, and who gained "
            f"or lost a bye; keep each person's direction exactly as written, and "
            f"never say anyone gained or lost a bye unless their line says so):\n- "
            + "\n- ".join(impact.get('what_this_result_did', [impact['explanation']])) + "\n"
            f"Structure: (1) open with the stakes paid off: what this result "
            f"actually did to the two managers who played it (who is in, who is "
            f"out, who got the bye), with the final score. That is the headline; "
            f"never bury it. (2) The sentence '{impact['sentence']}' word for word. "
            f"(3) The ripple for everyone else in one or two sentences, grouped "
            f"by what happened to them (e.g. who got in because of it, who got "
            f"knocked down a seed), not a clause-by-clause list and not 'instead "
            f"of' over and over. Use only the facts in these two paragraphs for "
            f"playoff and seed claims. The all-time series and player "
            f"performances are optional colour: cut them before cutting any of "
            f"the playoff story. Game facts:\n"
        )
    user = (
        intro +
        f"{json.dumps(context, indent=2)}\n\n"
        f"Mention the final score (high score first, e.g. '117.76 to 72.60', whoever it's about) and margin. If "
        f"all_time_smallest_margin_rank is present, this is a real, "
        f"verified fact: state that number as an ordinal (rank N is "
        f"'the Nth smallest margin of victory in league history', or "
        f"'tied for the Nth' if all_time_smallest_margin_tied is true) "
        f"— do not mention any total count of how many games are being "
        f"compared against, just the rank itself. This is a genuinely "
        f"rare, notable event and should be called out prominently, "
        f"not buried as an aside. If all_time_smallest_margin_rank is "
        f"absent, this margin is NOT among the smallest in league "
        f"history: never give it a league-history rank or call it one "
        f"of the closest games ever. If "
        f"all_time_meetings is "
        f"more than 1, you can briefly note this isn't their first "
        f"meeting. If you mention the all-time series, use series_story "
        f"(the verb says how it stood going in: extended a lead, took the lead, "
        f"tied it, or cut a lead) and keep who leads exactly as it says; don't "
        f"add the record going in, it's already implied. h2h_record is the all-time series AFTER this game (it already "
        f"counts this result); h2h_record_before_this_game is how it stood going "
        f"in. Write either one exactly as given (e.g. 'X leads Y-Z', or 'series "
        f"tied Y-Y') and never work out a series yourself — don't invent "
        f"details about those past games beyond what's given. If you say which "
        f"meeting this was, use meeting_label exactly as given — never work out "
        f"a meeting number yourself. If "
        f"top/bottom scorer fields are present, you can mention a "
        f"standout or disappointing individual performance if it fits "
        f"naturally, following the one-per-team limit above. "
        f"Never say when a player played, or in what order points came "
        f"in (late, last slot, Monday, Sunday night...), unless a "
        f"'played' day or the final_game_swing fields say so. If "
        f"final_game_swing is absent, there was no comeback: never call "
        f"the win a comeback or say who was ahead or behind going into "
        f"a late game. If "
        f"bench_swap_that_would_have_won is present, that's a real, "
        f"verified fact — a bench player who would have won the game if "
        f"started instead of the named starter — and it's usually prime "
        f"material for mocking whoever set that lineup. If "
        f"final_game_swing is present, that's a real, verified fact: "
        f"the manager named in leader_before_final_game was actually "
        f"ahead before {swing['game_type'] if (swing := context.get('final_game_swing')) else 'the final game'} "
        f"finished, but final_winner ended up taking the game — meaning "
        f"final_winner pulled off a genuine comeback, and "
        f"leader_before_final_game blew a lead they had going into that "
        f"last game. This is excellent, dramatic material and should "
        f"usually be mentioned prominently. final_game_players lists, "
        f"for each manager, EVERY starter who played in that final game "
        f"with their points; an empty list means that manager had nobody "
        f"left. Only those players' points came after the score_before "
        f"numbers, so credit the comeback (or the collapse) only to them "
        f"by name, and never to any other player. If "
        f"losing_team_final_game_players is present, these are real "
        f"starters from the LOSING team who played in the game named "
        f"by final_game_type — for each one, category "
        f"'good_but_not_enough' means they had a genuinely strong game "
        f"(15+ points) that still wasn't enough to save their manager "
        f"(great material for 'even his best player couldn't bail him "
        f"out' framing), and category 'bad_sealed_the_loss' means they "
        f"badly underperformed (under 11 points) and helped seal the "
        f"defeat (great material for blaming that specific player by "
        f"name for the loss). Use whichever categories are present as "
        f"real, specific material — don't invent a reason for the "
        f"performance, just state what happened. If "
        f"away_manager_background or home_manager_background is present "
        f"(especially for {loser or 'the loser'}, who lost this game), "
        f"use it as real ammunition — a bad career record, zero playoff "
        f"appearances, a background_note personality trait, etc. are all "
        f"fair game and encouraged, not just optional color."
    )
    return system, user, away_team, home_team


# --- Game of the Week (AI both picks and writes) ---------------------------

def competition_ranks(values):
    """{manager: rank}, highest value first, tied values sharing a rank
    (1, 2, 2, 4), the same way the Power Rankings table numbers ties.
    Managers with no value are left out."""
    ordered = sorted(((v, m) for m, v in values.items() if v is not None), reverse=True)
    ranks, prev = {}, None
    for i, (v, m) in enumerate(ordered):
        if v != prev:
            rank, prev = i + 1, v
        ranks[m] = rank
    return ranks


def build_enriched_matchups(upcoming, stats, lore, old_stats, rotation_state):
    """Shared data-gathering for both the selection and writing steps —
    computed once, used by whichever step needs it."""
    matchups = upcoming.get("matchups", [])
    if not matchups:
        return []

    standings = {}
    standings_rank = {}
    if stats.get("current_standings"):
        for i, row in enumerate(stats["current_standings"]["standings"]):
            standings[row["manager"]] = row
            standings_rank[row["manager"]] = i + 1  # already sorted with the real H2H/points tiebreak logic

    power = {}
    if stats.get("power_rankings"):
        for row in stats["power_rankings"]["rankings"]:
            power[row["manager"]] = row
    # League-wide ranks over all teams, not just this week's matchups:
    # the selection prompt only sees the matchups left after the Impact
    # Game filter, so it can't rank the league itself (TEST run
    # 2026-10-06 called a team tied for 7th "top 5" that way).
    power_rank = competition_ranks({m: r.get("power_score") for m, r in power.items()})
    points_rank = competition_ranks({m: r.get("points_scored") for m, r in power.items()})

    playoff_prob = {}
    pp = stats.get("playoff_probabilities")
    if pp and pp.get("visible"):
        for row in pp["managers"]:
            playoff_prob[row["manager"]] = row["probability"]

    def manager_context(name):
        p = power.get(name, {})
        wins = standings.get(name, {}).get("wins")
        losses = standings.get(name, {}).get("losses")
        games_played = (wins or 0) + (losses or 0)
        points_total = p.get("points_scored")
        # A single game isn't an "average" — need at least 2 games
        # played before this means anything as a season average.
        MIN_GAMES_FOR_AVERAGE = 2
        points_avg = (
            round(points_total / games_played, 2)
            if points_total is not None and games_played and games_played >= MIN_GAMES_FOR_AVERAGE
            else None
        )
        # Luck Factor (stats' schedule_difficulty) needs a real sample
        # too — 1-2 games isn't enough for "they've been lucky/unlucky"
        # to mean anything yet.
        MIN_GAMES_FOR_LUCK_FACTOR = 3
        # Handed over as a ready-made percentage ("+22.1%"), the same way
        # the site shows it, so the write-up never cites a raw decimal.
        raw_luck = p.get("schedule_difficulty")
        luck_factor = (
            f"{raw_luck * 100:+.1f}%"
            if raw_luck is not None and games_played and games_played >= MIN_GAMES_FOR_LUCK_FACTOR
            else None
        )
        ctx = {
            "season_standings_rank": standings_rank.get(name),
            "season_wins": wins,
            "season_losses": losses,
            "season_power_score": p.get("power_score"),
            "season_power_rank": power_rank.get(name),
            "season_points_avg": points_avg,
            "season_points_rank": points_rank.get(name),
            "season_luck_factor": luck_factor,
            "season_playoff_probability_pct": playoff_prob.get(name),
        }
        flavor = get_manager_flavor(name, stats, lore, rotation_state)
        if flavor:
            ctx["background"] = flavor
        pp_trend = get_playoff_probability_trend(name, old_stats, stats)
        if pp_trend:
            ctx["season_playoff_probability_trend"] = pp_trend
        return ctx

    enriched = []
    for m in matchups:
        away, home = m["away_manager"], m["home_manager"]
        away_wins, home_wins, h2h_ties = h2h_record(away, home, stats["games"])
        h2h_meetings = away_wins + home_wins + h2h_ties
        enriched.append({
            "away_manager": away, "away_team": m.get("away_team"),
            **{f"away_{k}": v for k, v in manager_context(away).items()},
            "home_manager": home, "home_team": m.get("home_team"),
            **{f"home_{k}": v for k, v in manager_context(home).items()},
            "all_time_meetings": h2h_meetings,
            "h2h_record": h2h_text(away, home, stats["games"]),
            # The game being previewed is the next one, so it's meeting n+1.
            "upcoming_meeting_label": meeting_label(h2h_meetings + 1),
        })
    return enriched


def add_selection_only_context(enriched, stats):
    """Returns a NEW list — the original enriched list (used later for
    writing, which needs the fairness-filtered version of career
    stats) is never mutated. Adds facts the selection step needs that
    writing either doesn't need or shouldn't see filtered: whether
    these two managers met in the playoffs last season, and their
    real, unfiltered championship/playoff history."""
    augmented = []
    for m in enriched:
        away, home = m["away_manager"], m["home_manager"]
        entry = dict(m)
        playoff_meeting = find_last_season_playoff_meeting(away, home, stats["games"])
        if playoff_meeting:
            entry["last_season_playoff_meeting"] = playoff_meeting
        entry["away_career_history"] = get_unfiltered_championship_history(away, stats)
        entry["home_career_history"] = get_unfiltered_championship_history(home, stats)
        augmented.append(entry)
    return augmented


def _margin_place(game, week_games):
    """'2nd', '3rd'... closest margin of the week, counting every game
    (the Impact Game included). Ties share a place."""
    return _ordinal(1 + sum(g["margin"] < game["margin"] for g in week_games))


def _blowout_place(game, week_games):
    """'the week's biggest blowout', or 'the 3rd-biggest blowout of the
    week' when bigger ones went to managers already featured elsewhere.
    Counts every game; ties share a place."""
    n = 1 + sum(g["margin"] > game["margin"] for g in week_games)
    return "the week's biggest blowout" if n == 1 else f"the {_ordinal(n)}-biggest blowout of the week"


def _ordinal(n):
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def meeting_label(n):
    """'their first meeting' or 'their 2nd all-time meeting' for the
    n-th game between two managers."""
    return "their first meeting" if n <= 1 else f"their {_ordinal(n)} all-time meeting"


_ORDINAL_WORDS = ["first", "second", "third", "fourth", "fifth", "sixth", "seventh",
                  "eighth", "ninth", "tenth", "eleventh", "twelfth"]
_COUNT_WORDS = ["one", "two", "three", "four", "five", "six", "seven", "eight",
                "nine", "ten", "eleven", "twelve"]
_ORDINAL_RE = re.compile(
    r"\b(" + "|".join(_ORDINAL_WORDS) + r"|\d+(?:st|nd|rd|th))"
    r"(\s+(?:all[- ]time\s+)?(?:meeting|matchup)\b)", re.I)
_COUNT_RE = re.compile(
    r"\b(" + "|".join(_COUNT_WORDS) + r"|\d+)(\s+(?:all[- ]time\s+)?meetings\b)", re.I)


def fix_meeting_count(text, n):
    """Correct any 'Nth meeting' / 'N meetings' phrase in a single-game
    recap to the real count n (the game just played included). The prompt
    already gives the AI meeting_label; this catches it when it miscounts
    anyway. Keeps the original style (word vs digits, capital letter)."""
    if not text or n < 1:
        return text

    def as_word(words, original, digits):
        if original[0].isdigit():
            return digits
        word = words[n - 1] if n <= len(words) else digits
        return word.capitalize() if original[0].isupper() else word

    def ordinal(m):
        return as_word(_ORDINAL_WORDS, m.group(1), _ordinal(n)) + m.group(2)

    def count(m):
        return as_word(_COUNT_WORDS, m.group(1), str(n)) + m.group(2)

    fixed = _COUNT_RE.sub(count, _ORDINAL_RE.sub(ordinal, text))
    if fixed != text:
        print(f"Corrected a meeting count in the narrative to {n}.")
    return fixed


def build_honorable_mention_prompt(game, week, year, stats, lore, old_stats, tone, reason, blowout_detail, rotation_state,
                                   week_games=None):
    """The week's Honorable Mention narrative — reuses the exact same
    shared fact-gathering as the Impact Game (build_game_narrative_context),
    just with its own framing and, in the blowout fallback tier, an
    instruction to drill into whichever team hit a real scoring
    extreme."""
    context, away, home, away_team, home_team, loser = build_game_narrative_context(
        game, week, year, stats, lore, old_stats, rotation_state
    )

    # A short, casual TAG only — deliberately NOT the mechanical
    # reasoning (standings rank, margin thresholds, "next-closest by
    # margin," etc.). The write-up should gesture at the vibe of why
    # this game stood out, never explain the selection process itself.
    # The margin tier names the game's real place among ALL the week's
    # games: it's often 3rd or later, since games with an already-featured
    # manager are skipped. Never call it "the next-closest" or "second".
    selection_hook = {
        "top6_matchup": "a genuine top-6 showdown",
        "next_closest_margin": (f"the {_margin_place(game, week_games)}-closest game of the week"
                                if week_games else "one of the week's closer games"),
        "biggest_blowout": (_blowout_place(game, week_games)
                            if week_games else "one of the week's lopsided games"),
    }[reason]
    context["selection_hook"] = selection_hook

    # Only one player total gets mentioned per team here, and it's not
    # "top and bottom for each team" like the Impact Game — it's
    # specifically the WINNING team's top scorer and the LOSING team's
    # bottom scorer. Drop whichever of the four possible scorer fields
    # don't match that (the winner's bottom scorer, the loser's top
    # scorer), so the AI physically can't reach for them.
    winner_side = "away" if game["away_score"] > game["home_score"] else "home"
    loser_side = "home" if winner_side == "away" else "away"
    context.pop(f"{winner_side}_bottom_scorer", None)
    context.pop(f"{loser_side}_top_scorer", None)

    blowout_instruction = ""
    if reason == "biggest_blowout" and blowout_detail:
        winner = away if game["away_score"] > game["home_score"] else home
        loser_name = home if winner == away else away
        extremes = []
        if blowout_detail.get("winner_scored_150_plus"):
            extremes.append(f"{winner} scored 150+ points — a genuinely huge individual week")
        if blowout_detail.get("loser_scored_under_100"):
            extremes.append(f"{loser_name} scored under 100 points — a genuinely bad individual week")
        if extremes:
            context["real_scoring_extreme"] = "; ".join(extremes)
            blowout_instruction = (
                " Since this game was selected as a blowout, spend real "
                "attention on real_scoring_extreme — drill into whichever team hit that "
                "extreme (150+ points, or under 100) rather than treating this as just "
                "another game recap; that extreme IS the story here."
            )

    system = (
        "You write short fantasy football recap blurbs for a private "
        "league's website — a group of 40-something guys who have known "
        "each other for years and enjoy busting each other's chops. "
        "This one is the week's HONORABLE MENTION game — a second "
        "featured game, distinct from the week's main Impact Game. "
        "selection_hook is a short phrase for the vibe of why this game "
        "stood out — you may work it into ONE casual, offhand clause "
        "near the top of the write-up (e.g. 'These two top-6 teams "
        "collided...' or 'this game was a blowout we had to write "
        "about...'), or skip it entirely if the game's own story is "
        "more interesting. If you say where this game ranked by margin, "
        "use selection_hook's exact place (e.g. '3rd-closest' or "
        "'3rd-biggest blowout') — never call it 'second-closest', "
        "'next-closest' or 'the biggest blowout' on your own. "
        "NEVER explain the actual selection process — "
        "no mention of standings rank, margin thresholds, 'closest "
        "matchup among top-6 teams,' or why the Impact Game wasn't "
        "picked instead. A passing reference to the vibe, not a "
        "justification.\n\n"
        f"{tone}\n\n"
        "The recap must be between 90 "
        "and 110 words — this is a hard requirement, not a suggestion. "
        "Use ONLY the facts given — never invent player names, stats, "
        "plays, or background details beyond what's provided. Do not use "
        "markdown formatting. Do NOT start with the manager names or a "
        "'ManagerA vs ManagerB:' prefix — that's shown separately on the "
        "page. Just start straight into the recap itself. EVERY field "
        "given is prefixed with either 'season_' or 'career_' to show "
        "its scope — whenever you state ANY number from a season_ or "
        "career_ field, you MUST include a matching word in the "
        "sentence itself ('this season', 'career', 'all-time', etc.) "
        "so a reader always knows which scope it's from — never state "
        "a number without that context." + blowout_instruction + " Whenever you "
        "state a point total, always write it as 'X points' or "
        "'X.X points' — never a bare number on its own. Whenever you "
        "state a percentage (playoff probability or anything else), "
        "always write it as 'X%' or 'X.X%' — never spell out 'percent' "
        "as a word. Win percentages (career_win_pct or any other "
        "win_pct field) are given as decimals (e.g. 0.6818) — always "
        "convert to a whole-number percentage rounded to ONE decimal and "
        "spell out the words, e.g. 'a 68.2 career winning percentage' — "
        "never write the raw decimal or abbreviate to 'win pct'. Mention AT MOST "
        "ONE player from each team, total — the WINNING team's top "
        "scorer (if a top_scorer field is present for them) and the "
        "LOSING team's bottom scorer (if a bottom_scorer field is "
        "present for them). Do not mention the winning team's bottom "
        "scorer or the losing team's top scorer even if you can infer "
        "them — those fields have deliberately been left out of what "
        "you're given specifically so they can't be mentioned. Use "
        "ONLY the specific players named in whichever scorer fields "
        "are actually present — never reference, name, or invent stats "
        "for any other player not explicitly provided. If both "
        "qualifying fields are present, frame them together as a "
        "dramatic contrast in one sentence — the big performance "
        "against the weak one. Vary the "
        "verb and the adjective each time rather than reusing the same "
        "phrasing. EVERY player field is prefixed 'away_' or 'home_' — "
        "that prefix is the ONLY source of truth for which manager that "
        "player belongs to: an away_ field belongs to "
        f"{away} ({away_team}), and a home_ field belongs to {home} "
        f"({home_team}). Before writing a sentence that names a player, "
        "re-check which prefix their field had and confirm you're "
        "crediting or blaming the correct manager — do NOT swap a player "
        "to the other manager's side, and do not guess a player's team "
        "from your own general knowledge of the NFL; the away_/home_ "
        "prefix is the only fact that matters here. If you mention "
        "playoff chances or probability for a manager, you MUST cite "
        "both their previous_week_pct and current_week_pct numbers from "
        "their season_playoff_probability_trend field if it's present — never "
        "make a vague qualitative claim about playoff odds without "
        "those two real numbers. If that field isn't present for a "
        "manager, don't speculate about their playoff chances at all, "
        "and never describe a change in them. If previous_week_pct "
        "equals current_week_pct, say it held steady."
    )
    user = (
        f"Write the Honorable Mention recap for this Week {week}, {year} game:\n"
        f"{json.dumps(context, indent=2)}\n\n"
        f"Mention the final score (high score first, e.g. '117.76 to 72.60', whoever it's about) and margin. If all_time_meetings is "
        f"more than 1, you can briefly note this isn't their first "
        f"meeting. h2h_record is the all-time series AFTER this game (it already "
        f"counts this result); h2h_record_before_this_game is how it stood going "
        f"in. Write either one exactly as given (e.g. 'X leads Y-Z', or 'series "
        f"tied Y-Y') and never work out a series yourself — don't invent "
        f"details about those past games beyond what's given. If you say which "
        f"meeting this was, use meeting_label exactly as given — never work out "
        f"a meeting number yourself. If "
        f"a top_scorer or bottom_scorer field is present, mention it "
        f"following the winner-top-scorer / loser-bottom-scorer-only "
        f"rule above. "
        f"Never say when a player played, or in what order points came "
        f"in (late, last slot, Monday, Sunday night...), unless a "
        f"'played' day or the final_game_swing fields say so. If "
        f"final_game_swing is absent, there was no comeback: never call "
        f"the win a comeback or say who was ahead or behind going into "
        f"a late game. If "
        f"bench_swap_that_would_have_won is present, that's a real, "
        f"verified fact — a bench player who would have won the game if "
        f"started instead of the named starter — and it's usually prime "
        f"material for mocking whoever set that lineup. If "
        f"final_game_swing is present, that's a real, verified fact: "
        f"the manager named in leader_before_final_game was actually "
        f"ahead before {swing['game_type'] if (swing := context.get('final_game_swing')) else 'the final game'} "
        f"finished, but final_winner ended up taking the game. "
        f"final_game_players lists, for each manager, EVERY starter who "
        f"played in that final game with their points (an empty list "
        f"means nobody was left); credit the comeback or collapse only "
        f"to those players, never to anyone else. If "
        f"away_manager_background or home_manager_background is present "
        f"(especially for {loser or 'the loser'}, who lost this game), "
        f"use it as real ammunition — a bad career record, zero playoff "
        f"appearances, a background_note personality trait, etc. are all "
        f"fair game and encouraged, not just optional color."
    )
    return system, user, away_team, home_team


def build_matchup_selection_prompt(enriched, criteria):
    """Selection ONLY — no tone, no formatting rules, no writing. Just
    picks a matchup and outputs the two manager names plus one short
    reasoning line. Keeping this call narrow and simple is what makes
    it fast and reliable — the model doesn't have to juggle selection
    logic and a dozen style rules in the same pass. The reasoning line
    is for the run log only (so you can audit why a pick was made),
    never shown on the site itself."""
    system = (
        "You pick the single most compelling upcoming matchup from a "
        "list for a fantasy football league, based on the selection "
        "criteria given. You MUST pick one of the matchups every "
        "single time, even if none of them perfectly satisfy the "
        "criteria — if nothing clearly fits, use your best judgment "
        "to pick the closest available match. Respond with EXACTLY "
        "two lines and nothing else: "
        "line 1 is the two manager names in the exact format "
        "'ManagerA vs ManagerB'; "
        "line 2 is a single brief sentence explaining which part of "
        "the criteria this pick satisfies and why, referencing the "
        "specific real stats that drove the decision. No other text, "
        "no markdown, no extra lines. "
        "If a matchup has a last_season_playoff_meeting field, that "
        "means these two managers actually played each other in the "
        "playoffs (possibly the Championship) last season — this is "
        "exactly what criteria referring to a 'rematch' or 'repeat' "
        "of a playoff/championship game from last year means; check "
        "for this field directly rather than trying to infer it from "
        "h2h_record or all_time_meetings, which don't carry this "
        "detail. For criteria referring to 'prior season champions,' "
        "use each manager's away_career_history / home_career_history "
        "field (career_championships > 0 means that manager has won "
        "a championship before) — this is the complete, real history "
        "and should be used directly rather than any other field. "
        "season_standings_rank, season_power_rank and season_points_rank "
        "are already computed across the WHOLE league (tied teams share "
        "a rank) — use them as given; never re-rank teams from the "
        "matchups listed, which may not include every team. When the "
        "criteria are a numbered list, check each tier in order against "
        "every matchup and pick from the first tier that any matchup "
        "satisfies; name that tier in line 2."
    )
    user = (
        f"Selection criteria: {criteria}\n\n"
        f"This week's matchups:\n{json.dumps(enriched, indent=2)}"
    )
    return system, user


# --- Playoffs (Quarterfinal / Semifinal / Championship) ------------------

REGULAR_SEASON_WEEKS = 14  # matches ingest_csv.py's REGULAR_SEASON_GAMES convention


def _local_week_sort_key(week):
    """Local copy of ingest_csv.py's _week_sort_key — this file doesn't
    import ingest_csv.py, so a small duplicate is simpler than a
    cross-file import for one helper."""
    w = str(week)
    if w.startswith("P"):
        return 100 + int(w[1:])
    return int(w)


def determine_recap_phase(all_games, year):
    """
    Which of the 5 page-states this run should produce, based on the
    most recently completed week's game_type for `year` — not a
    calendar date, so this holds regardless of how long a round takes
    to finish. Returns one of:
      "regular"            — any regular-season week except the 14th
      "week14_done"         — Week 14 (last regular week) just finished
      "qf_done"             — Quarterfinals (P1) just finished
      "sf_done"             — Semifinals (P2) just finished
      "championship_done"   — Championship (P3) just finished (season over)
    """
    year_games = [g for g in all_games if g["year"] == year]
    if not year_games:
        return "regular"
    last = max(year_games, key=lambda g: _local_week_sort_key(g["week"]))
    if last["game_type"] == "Championship":
        return "championship_done"
    if last["game_type"] == "Semifinal":
        return "sf_done"
    if last["game_type"] == "Quarterfinal":
        return "qf_done"
    if last["week"] == str(REGULAR_SEASON_WEEKS):
        return "week14_done"
    return "regular"


def build_playoff_recap_prompt(game, round_label, week, year, stats, lore, old_stats, tone, rotation_state):
    """
    Recaps ONE already-played playoff game (a Quarterfinal or Semifinal —
    the Championship uses build_championship_prompt instead, since that
    one has a different word count and a second focus). Reuses the same
    shared context-gathering as the regular-season Impact Game recap;
    only the framing differs — every playoff game gets its own write-up
    here, not just the closest one.
    """
    context, away, home, away_team, home_team, loser = build_game_narrative_context(
        game, week, year, stats, lore, old_stats, rotation_state
    )
    context["round"] = round_label
    # Both teams are already in the playoffs: odds of making them mean nothing now.
    context.pop("away_season_playoff_probability_trend", None)
    context.pop("home_season_playoff_probability_trend", None)
    # career_playoff_appearances counts finished seasons only, so the AI said
    # a manager who had just won a playoff game had "zero playoff
    # appearances" (2026 Quarterfinals). Count this trip too, and say so.
    for key in ("away_manager_background", "home_manager_background"):
        bg = context.get(key)
        if bg and bg.get("career_playoff_appearances") is not None:
            bg = dict(bg)
            bg["career_playoff_appearances_including_this_season"] = bg.pop("career_playoff_appearances") + 1
            context[key] = bg

    system = (
        "You write short fantasy football playoff recap blurbs for a "
        "private league's website — a group of 40-something guys who "
        "have known each other for years and enjoy busting each "
        "other's chops.\n\n"
        f"{tone}\n\n"
        f"This is a {round_label} game — real playoff stakes, treat it "
        "with more weight than a regular-season recap. "
        "The recap must be between 140 and 160 words — a hard "
        "requirement, not a suggestion. Use ONLY the facts given — "
        "never invent player names, stats, plays, or background "
        "details beyond what's provided. Do not use markdown "
        "formatting. Do NOT start with the manager names or a "
        "'ManagerA vs ManagerB:' prefix — that's shown separately on "
        "the page. Just start straight into the recap itself. EVERY "
        "field given is prefixed with either 'season_' or 'career_' to "
        "show its scope — whenever you state ANY number from a "
        "season_ or career_ field, you MUST include a matching word in "
        "the sentence itself so a reader always knows which scope it's "
        "from. Whenever you state a player's point total, always "
        "write it as 'X points' or 'X.X points' — never a bare number "
        "alone. Mention AT MOST one standout and ONE disappointing "
        "performance per team, and ONLY the specific players named in "
        "the top/bottom scorer fields given. EVERY player field is "
        "prefixed 'away_' or 'home_' — that prefix is the ONLY source "
        f"of truth for which manager that player belongs to: away_ "
        f"fields belong to {away} ({away_team}), and home_ fields "
        f"belong to {home} ({home_team}). Before writing a sentence "
        "that names a player, re-check which prefix their field had — "
        "do NOT swap a player to the other manager's side. If "
        "away_manager_background or home_manager_background is "
        f"present (especially for {loser or 'the loser'}), use it as "
        "real ammunition, not just optional color."
    )
    user = (
        f"Write the recap of this {year} {round_label} game (never call it "
        f"a week number):\n{json.dumps(context, indent=2)}\n\n"
        f"Mention the final score (high score first, e.g. '117.76 to 72.60', whoever it's about) and margin. This is a real playoff "
        f"elimination game (or the path to the championship) — the "
        f"stakes matter, make that clear."
    )
    return system, user, away_team, home_team


PLAYOFF_RECAP_ROUNDS = {"qf_done": "Quarterfinal", "sf_done": "Semifinal"}


def generate_playoff_recaps(round_label, year, stats, lore, old_stats, tone, rotation_state):
    """A recap for EVERY game of the playoff round just played (the
    Quarterfinals or the Semifinals: two games each). Replaces the
    single Impact Game in those weeks. Each recap fails softly on its own."""
    games = [g for g in stats["games"] if g["year"] == year and g["game_type"] == round_label]
    recaps = []
    for g in sorted(games, key=lambda g: (g["away_manager"], g["home_manager"])):
        eg = enrich_game(g, stats)
        # Lineups are saved under ESPN's week number (P1 = Week 15).
        espn_week = REGULAR_SEASON_WEEKS + int(str(g["week"]).lstrip("P"))
        entry = {
            "round": round_label,
            "away_manager": g["away_manager"], "away_team": g["away_team"], "away_score": g["away_score"],
            "home_manager": g["home_manager"], "home_team": g["home_team"], "home_score": g["home_score"],
            "text": None,
        }
        try:
            system, user, _, _ = build_playoff_recap_prompt(
                eg, round_label, espn_week, year, stats, lore, old_stats, tone, rotation_state)
            entry["text"] = fix_seeds(fix_meeting_count(call_claude(system, user), eg["all_time_meetings"]))
            print(f"{round_label} recap written: {g['away_manager']} vs {g['home_manager']}.")
        except Exception as e:
            print(f"WARNING: {round_label} recap failed for {g['away_manager']} vs {g['home_manager']}: {e}")
        recaps.append(entry)
    return recaps


def get_champion_season_summary(manager, year, all_games):
    """
    Factual season-long trajectory for the CHAMPION, for the
    Championship write-up's second half. Purely computed from the game
    log — regular-season record, and the path through the playoff
    bracket to get here. Nothing here is AI-invented.
    """
    season_games = [g for g in all_games if g["year"] == year]
    reg = [g for g in season_games if g["game_type"] == "Regular"
          and (g["away_manager"] == manager or g["home_manager"] == manager)]
    wins = sum(1 for g in reg if not g["tie"] and g["winner"] == manager)
    losses = sum(1 for g in reg if not g["tie"] and g["loser"] == manager)

    playoff_games = [g for g in season_games if g["game_type"] != "Regular"
                     and (g["away_manager"] == manager or g["home_manager"] == manager)]
    path = []
    for g in sorted(playoff_games, key=lambda g: _local_week_sort_key(g["week"])):
        opponent = g["home_manager"] if g["away_manager"] == manager else g["away_manager"]
        own_score = g["away_score"] if g["away_manager"] == manager else g["home_score"]
        opp_score = g["home_score"] if g["away_manager"] == manager else g["away_score"]
        path.append({"round": g["game_type"], "opponent": opponent,
                     "own_score": own_score, "opponent_score": opp_score})

    return {
        "regular_season_record": f"{wins}-{losses}",
        "path_to_championship": path,
    }


def build_championship_prompt(game, week, year, stats, lore, old_stats, tone, rotation_state):
    """
    The Championship write-up — the only playoff piece with a second
    focus (the champion's season), so it gets its own prompt rather than
    reusing build_playoff_recap_prompt. Deliberately does NOT include
    the loser's manager_flavor/background at all — this write-up is
    about the champion, not a recap of who lost.
    """
    context, away, home, away_team, home_team, loser = build_game_narrative_context(
        game, week, year, stats, lore, old_stats, rotation_state
    )
    champion = game["winner"]
    champion_team = away_team if champion == away else home_team
    context["champion_season_summary"] = get_champion_season_summary(champion, year, stats["games"])
    # This write-up is about the champion's title, not the runner-up's
    # background — drop the loser's flavor so it isn't used as filler.
    loser_side = "away_manager_background" if loser == away else "home_manager_background"
    context.pop(loser_side, None)

    system = (
        "You write the season-ending CHAMPIONSHIP write-up for a "
        "private fantasy football league's website — a group of "
        "40-something guys who have known each other for years and "
        "enjoy busting each other's chops. This is the single biggest "
        "piece of the season.\n\n"
        f"{tone}\n\n"
        "The write-up must be between 270 and 300 words — a hard "
        "requirement, not a suggestion. Split it into two clear "
        "parts: roughly the first half recaps the Championship game "
        "itself (final score, margin, standout/weak performances if "
        "given), and the second half recaps the CHAMPION's season as "
        "a whole — champion_season_summary gives their real regular "
        "season record and their actual path through the playoff "
        "bracket (round by round, real opponents and scores) to reach "
        "this game. Use ONLY those facts to tell that story — don't "
        "invent what any game 'must have' looked like beyond what's "
        "given. Use ONLY the facts given elsewhere too — never invent "
        "player names, stats, or background details not provided. Do "
        "not use markdown formatting. Do NOT start with the manager "
        "names or a prefix — that's shown separately on the page. "
        f"{champion} ({champion_team}) is this season's champion — "
        "the tone should reflect that, triumphant rather than a "
        "neutral recap. EVERY player field is prefixed 'away_' or "
        "'home_' — that prefix is the ONLY source of truth for which "
        "manager a player belongs to; do not swap sides."
    )
    user = (
        f"Write the Championship write-up for the {year} season, Week "
        f"{week}:\n{json.dumps(context, indent=2)}"
    )
    return system, user, away_team, home_team


def build_playoff_preview_prompt(away, home, all_games, stats, lore, old_stats,
                                 tone, rotation_state, round_label, word_min, word_max):
    """
    Previews an UPCOMING playoff matchup (the pairing is already fully
    determined by the bracket — no selection step needed, unlike the
    regular-season Game of the Week). Deliberately simpler than the
    regular-season preview prompt: no playoff-probability-trend or
    Luck Factor framing, since those stop meaning anything once
    a manager is already in the bracket.
    """
    away_flavor = get_manager_flavor(away, stats, lore, rotation_state)
    home_flavor = get_manager_flavor(home, stats, lore, rotation_state)
    away_wins, home_wins, ties = h2h_record(away, home, all_games)

    context = {
        "round": round_label,
        "away_manager": away, "home_manager": home,
        "away_manager_background": away_flavor, "home_manager_background": home_flavor,
        "h2h_record": h2h_text(away, home, all_games),
        "all_time_meetings": away_wins + home_wins + ties,
    }

    system = (
        f"{tone}\n\n"
        f"You are writing a short preview of an upcoming {round_label} "
        "matchup for a private fantasy football league's website — "
        "real playoff stakes, not a regular-season game. The preview "
        f"must be between {word_min} and {word_max} words — a hard "
        "requirement, not a suggestion. Use ONLY the facts given — "
        "never invent player names, projections, stats, or background "
        "details not provided. Do not use markdown formatting. If "
        "manager_background is present for either side, that's real "
        "ammunition — a bad career record, personality trait, etc. — "
        "fair game and encouraged. If h2h_record is present, use it "
        "for real color (don't invent anything beyond what's given). "
        "You MUST start your response with the two manager names in "
        "the exact format 'ManagerA vs ManagerB: ' (this prefix is for "
        "internal tracking and will be removed before anyone sees it, "
        "so it does not count toward the word limit)."
    )
    user = f"Write the preview for this {round_label} matchup:\n{json.dumps(context, indent=2)}"
    return system, user


# --- Post-Season section (publications after Week 14, the quarterfinals and
# the semifinals). postseason.py computes every fact; these prompts only
# write them up. Replaces Game of the Week in those weeks.

POSTSEASON_FACT_RULES = (
    "Use ONLY the facts given — never invent player names, stats, scores, "
    "history or background beyond what's provided. Do not use markdown "
    "formatting. Whenever you state a point total, write it as 'X points'. "
    "Whenever you state a percentage, write it as 'X%'. Do not start with "
    "the manager's name followed by a colon. Write the facts as plain "
    "English, never field names. Never name a month or a calendar date "
    "(say 'Week 9', not 'October'). The league has 12 teams: a rank of 12 "
    "is last; never call any other rank last or 'the bottom'. Every "
    "statement must be one of the facts given, stated plainly. Assume "
    "nothing: never guess a cause, a motive, a feeling, or what 'probably' "
    "happened or decided something; never read meaning into a number "
    "beyond what it says (a luck factor is a number, not proof of "
    "anything); never calculate a new number (a difference, a total, an "
    "average or a count): use numbers exactly as given, rounded at most. "
    "Jokes and insults are welcome only when the fact under them is given; "
    "use manager_background as written, without adding to it. Never say "
    "something was the only, first, last, best or worst one, or that a "
    "team never or always did something, unless a fact says exactly that. "
    "Every score and point total is followed by the word 'points'. Write every "
    "game score high score first ('117.76 to 72.60'), whichever team the "
    "sentence is about. Write every seed as 'N-seed' ('the 3-seed', 'a 1-seed'), "
    "never 'seed 3', 'seed-3', '#3 seed' or 'No. 3 seed'."
)


_NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _unbacked_numbers(text, facts_text):
    """Numbers in the AI's text that aren't a number from the facts (or a
    rounding of one, or a decimal fact written as a percentage)."""
    known = {6, 12, 14}  # playoff spots, teams, regular-season weeks
    for tok in _NUM_RE.findall(facts_text):
        x = float(tok.replace(",", ""))
        known.update({round(x, 2), round(x, 1), round(x)})
        if 0 < x < 1:
            known.update({round(x * 100, 1), round(x * 100)})
    bad = []
    for tok in _NUM_RE.findall(text):
        x = float(tok.replace(",", "").rstrip("."))
        if round(x, 2) not in known and tok not in bad:
            bad.append(tok)
    return bad


def fix_seeds(text):
    """Seeds are always written 'N-seed': 'seed 3', 'seed-3', '#3 seed',
    'No. 3 seed' and '3 seed' all become '3-seed'."""
    if not text:
        return text
    text = re.sub(r"\b[Ss]eed[\s-]+(?:#|No\.\s*)?(\d+)\b", r"\1-seed", text)
    text = re.sub(r"(?:#|\bNo\.\s*)(\d+)[\s-]+seed\b", r"\1-seed", text)
    return re.sub(r"\b(\d+) seed\b", r"\1-seed", text)


def _clean(text):
    """No markdown emphasis: the page shows text as written."""
    if not text:
        return text
    text = fix_seeds(text)
    text = re.sub(r"\*+", "", text)
    # House wording: "outscored", never "out-pointed".
    text = re.sub(r"\bout-?point(ed|ing|s)?\b",
                  lambda m: "outscor" + {"ed": "ed", "ing": "ing", "s": "es"}.get(m.group(1) or "", "e"),
                  text, flags=re.IGNORECASE)
    # 1682.82 -> 1,682.82 (point totals; plain years have no decimals)
    return re.sub(r"(?<![\d,.])(\d{4,})(?=\.\d)", lambda m: f"{int(m.group(1)):,}", text)


def call_claude_checked(system, user, label, max_words=None, min_words=None):
    """call_claude, then one retry if the text uses numbers that aren't in
    the facts, runs over max_words, or falls short of min_words."""
    text = _clean(call_claude(system, user))
    bad = _unbacked_numbers(text or "", user)
    words = len((text or "").split())
    too_long = bool(max_words and words > max_words)
    too_short = bool(min_words and words < min_words)
    if text and (bad or too_long or too_short):
        notes = []
        if bad:
            print(f"  {label}: numbers not in the facts {bad}; rewriting once.")
            notes.append(f"It used these numbers, which are not in the facts: "
                         f"{', '.join(bad)}. Use only numbers given above, and assume nothing.")
        if too_long:
            print(f"  {label}: {words} words, over {max_words}; rewriting once.")
            notes.append(f"It was {words} words; the limit is {max_words}.")
        if too_short:
            print(f"  {label}: {words} words, under {min_words}; rewriting once.")
            notes.append(f"It was {words} words; it must be at least {min_words}. Cover more of "
                         "the facts given; never pad.")
        text = _clean(call_claude(system, user + "\n\nYour previous draft broke the rules. "
                                  + " ".join(notes) + " Write it again."))
        still = _unbacked_numbers(text or "", user)
        if still:
            print(f"WARNING: {label}: still uses numbers not in the facts: {still}")
        if max_words and len((text or "").split()) > max_words:
            print(f"WARNING: {label}: still {len(text.split())} words, over {max_words}.")
        if min_words and len((text or "").split()) < min_words:
            print(f"WARNING: {label}: still {len((text or '').split())} words, under {min_words}.")
    return text

POSTSEASON_LABEL_MEANINGS = {
    "By the Skin of Their Teeth": "barely got in: the last seed, a tiebreaker, or not clinched until the final week",
    "Late-Season Surge": "was outside the playoff picture after the midpoint and closed hot",
    "Held On for Dear Life": "was near the top around Week 10, then slid so far the playoff spot itself was in doubt until late, but still got in",
    "Ran Out of Gas": "was at or near the top for much of the season and clinched early, then faded down the stretch and finished lower than it ran most of the year; the playoff spot was never in danger",
    "Wire to Wire": "was #1 in the standings every week from Week 3 to the end of the regular season",
    "Never a Doubt": "was in the top 6 nearly all season and clinched early",
    "Steady Climb": "a steady, unspectacular path into the field",
    "Top Dog": "finished as the 1 seed",
    "Early Lock": "clinched a playoff spot early (by Week 11)",
    "Late Bloomer": "had a losing record at the halfway point and still made the playoffs",
    "Mr. Consistent": "had the steadiest week-to-week scoring of the six playoff teams",
    "Wild Ride": "had the most up-and-down week-to-week scoring of the six playoff teams",
}


def build_how_we_got_here_prompt(story, tone):
    """'How we got here': one playoff team's season in 4-5 sentences,
    built around its computed story label."""
    # luck_factor stays out: given it, the AI keeps reading meaning into it.
    facts = {k: v for k, v in story.items() if v is not None and k not in (
        "last_4_wins", "luck_factor", "label_fits", "at_1_from_week_3", "first_half_wins", "first_half_losses")}
    # Say exactly what each clinch was: a playoff spot, or a bye.
    if "clinch_week" in facts:
        facts["clinched_playoff_spot_week"] = facts.pop("clinch_week")
    if not facts.get("has_bye"):
        facts.pop("has_bye", None)
    # "Longest losing streak: 1" came out as "only ever lost once in a row".
    if facts.get("longest_losing_streak") == 1:
        del facts["longest_losing_streak"]
        facts["never_lost_two_in_a_row"] = True
    facts["story_label_meaning"] = POSTSEASON_LABEL_MEANINGS.get(story["label"], "")
    system = (
        f"{tone}\n\n"
        "You are writing the 'How We Got Here' blurb for one playoff team on a "
        "private fantasy football league's website: how their regular season "
        "went and how they made the playoffs. story_label is the angle: build "
        "the blurb around it, and you may use that exact phrase once. Never "
        "dispute, question or undercut it ('never a doubt is a stretch'). The "
        "record counts every loss: never call one loss the only stain or the "
        "record spotless unless it has no losses. Never use "
        "the phrase of any other angle, and never call the label a title or "
        "say the season 'says' it. Write exactly 4 or 5 sentences, 90 to 120 "
        "words in total; that is a hard limit. "
        "Use the facts that tell the story (clinch week, worst point in the "
        "standings, late-season record, streaks, a tiebreaker that decided "
        "their seed, a signature win or ugly loss) — don't list every number. "
        "clinched_playoff_spot_week: they had mathematically clinched a playoff "
        "spot by that week (say 'by Week N'); if it is absent they didn't clinch "
        "one until the final week. has_bye means their seed comes with a "
        "first-round bye; clinched_bye_week: they had locked up the bye by that "
        "week (say 'by Week N'), and if it is "
        "absent with has_bye, the bye wasn't settled until the final week. Name "
        "each clinch for what it was (a playoff spot or the bye), never just "
        "'clinched'. If seed_tiebreak is present, their seed came down to a "
        "tiebreaker: say who they were tied with and at what record, how it was "
        "decided, and exactly what_it_decided (e.g. the last bye, and where the "
        "other team ended up); never reduce it to just a seed number. " + POSTSEASON_FACT_RULES
    )
    return system, f"Write the blurb for this team:\n{json.dumps(facts, indent=2)}"


def build_whos_who_prompt(career, flavor, tone):
    """'Who's who': a snarky broadcaster take on one playoff manager's
    track record — a joke built from a stat, not a stat list."""
    facts = dict(career)
    if flavor:
        facts["manager_background"] = flavor
    system = (
        f"{tone}\n\n"
        "You are a snarky sports broadcaster writing the 'Who's Who' line for "
        "one manager in a private fantasy football league's playoffs. 2 or 3 "
        "sentences, 35 to 60 words. Do NOT recite stats — pick the one or two "
        "facts with the most comedic potential and spin them, like: \"Greg's "
        "in his fourth playoffs, nothing new for him\" or \"This is Dan's first "
        "playoff appearance, we can hear his knees shaking from here.\" "
        "playoff_appearance_number counts this season; first_playoff_appearance "
        "true means this is their first ever. points_titles and championships "
        "list seasons. manager_background is real ammunition if present. "
        + POSTSEASON_FACT_RULES
    )
    return system, f"Write the line for this manager:\n{json.dumps(facts, indent=2)}"


def build_points_champion_prompt(facts, tone):
    """The Points Champion write-up under the Impact Game after Week 14."""
    system = (
        f"{tone}\n\n"
        "You are writing the Points Champion write-up for a private fantasy football "
        "league's website: the manager who scored the most regular-season points. "
        "Write 5 to 7 sentences, 100 to 150 words, on how they won it. You must "
        "mention their points_per_game, their biggest_week (week, points and "
        "opponent), weeks_with_the_leagues_highest_score, and their "
        "average_scoring_margin, worded as 'outscored opponents by X points per "
        "game on average' (if it is negative: 'was outscored by X points per game "
        "on average'); never 'out-pointed' or any other verb. Then their history: previous_points_titles are seasons "
        "they already won it (if any, say so); previous_seasons gives every earlier "
        "season's points rank, and points_behind_the_champion says how close they "
        "came when they didn't win. If they have never won it before, say this is "
        "their first, and use how close they came. If previous_seasons is empty, "
        "this is their first season in the league's records. "
        + POSTSEASON_FACT_RULES
    )
    return system, f"Write the Points Champion write-up:\n{json.dumps(facts, indent=2)}"


LAST_PLACE_PUNISHMENT_PATH = SCRIPT_DIR / "last_place_punishment.json"


def last_place_punishment(year):
    try:
        with open(LAST_PLACE_PUNISHMENT_PATH) as f:
            return (json.load(f).get("punishments") or {}).get(str(year)) or None
    except (OSError, ValueError):
        return None


def build_see_you_prompt(story, flavor, tone, punishment):
    """'See you next year': a brutal, witty send-off for one team that
    missed the playoffs, 3-5 sentences."""
    facts = {k: v for k, v in story.items() if v is not None}
    if story.get("eliminated_by_week") is None:
        facts["eliminated_in_the_final_week"] = True
    if story.get("last_place"):
        if story.get("clinched_last_place_by_week") is None:
            facts["last_place_not_settled_until_the_final_week"] = True
        facts["pending_punishment"] = punishment or (
            "a punishment awaits: call it just 'the punishment' or 'a punishment', "
            "with no details or guesses about what it is")
    if flavor:
        facts["manager_background"] = flavor
    must = ""
    if story.get("last_place"):
        must = ("This team finished LAST. You must say so plainly, say the week they "
                "locked up last place (clinched_last_place_by_week: 'by Week N'; or that "
                "it wasn't settled until the final week), and call out the pending "
                "punishment exactly as pending_punishment describes it. ")
    system = (
        f"{tone}\n\n"
        "You are writing the 'See You Next Year' send-off for one team that missed "
        "the playoffs in a private fantasy football league. Be brutally honest about "
        "why they were bad, with sharp, witty put-downs. Write 3 to 5 sentences, 50 "
        "to 100 words. final_rank is where they finished out of teams_in_league. "
        "eliminated_by_week: they were mathematically out of the playoffs by that "
        "week (say 'by Week N'); eliminated_in_the_final_week means they hung on to "
        "a chance until Week 14. A high points_against_rank (1 = most points scored "
        "against them) is bad luck, a low points_rank (1 = most points) is bad "
        "football: roast the right one. " + must + POSTSEASON_FACT_RULES
    )
    return system, f"Write the send-off for this team:\n{json.dumps(facts, indent=2)}"


POSTSEASON_ROUND_STYLE = {
    "Quarterfinal": (120, 160, "a first-round playoff preview"),
    "Semifinal": (210, 240, "a semifinal preview: really dramatic, with real pomp and "
                  "circumstance; the stakes are a trip to the championship game"),
    # Three times the semifinal previews.
    "Championship": (630, 720, "THE championship game preview — the biggest stage of the "
                     "season and the centerpiece of the page. Make it feel like a "
                     "title-fight hype piece"),
}


RIVALRY_ANGLES = {
    "clash_of_titans": "a CLASH OF TITANS: both managers have won a championship. Stack up "
                       "their trophies side by side and make it feel like two heavyweights "
                       "colliding",
    "champion_vs_veteran": "a CHAMPION vs a VETERAN: only one manager has won a championship. "
                           "Play the champion as the established power and the other as a "
                           "hungry veteran chasing a first title",
    "rags_to_riches": "a RAGS TO RICHES story: neither manager has ever won a championship. "
                      "Play up that one of them is two wins from going from nothing to the "
                      "top",
}


def rivalry_instructions(rivalry):
    """The head-to-head-first framing for a semifinal preview."""
    return (
        "This preview is about the RIVALRY first: spend most of it on the head-to-head "
        "history in `rivalry`. Cover: the all-time record; if all_time_meetings is present, "
        "how many times they have met and where that ranks among all "
        "league_pairings_that_have_met (meetings_rank_among_all_league_pairings; say 'tied "
        "for' if meetings_rank_is_tied), and if it is absent, never state how many times they "
        "have met; every previous playoff meeting, by year, round, winner and score; if "
        "rematch_of is present, sell it hard as a rematch (and say so if it was last "
        "season); and each manager's championship titles, championship-game losses and "
        "points titles, by year, plus the combined totals. A championship title already "
        "means they reached that championship game: never also call it a championship-game "
        "appearance or trip; only championship_game_losses are extra trips. If they have "
        "never met in the playoffs, say this is their first playoff meeting. "
        f"The angle is {RIVALRY_ANGLES[rivalry['angle']]}. Only a manager with a "
        "championship title may be called a giant, titan, heavyweight, champion, dynasty or "
        "anything like it. A manager without one is always '<adjective> veteran' (pick an "
        "adjective the facts support, e.g. 'battle-tested veteran' for one with playoff wins, "
        "'snakebitten veteran' for one with a championship-game loss), however many points "
        "titles or title-game trips they have. Player points are TOTALS over the span the "
        "field names (the season, or the last 3 games): never call one a single game's "
        "score. Season form, players and the win "
        "chance are supporting detail only. Never call it a rivalry 'for the ages' or "
        "'storied' unless the numbers back it up. Two or three paragraphs separated by "
        "blank lines. "
    )


def add_game_flow(mu, year, all_games):
    """How each finalist's playoff games actually went, for the championship
    preview: the margin, and who led going into the week's last game. Without
    it the AI guessed (TEST run 2025: "neither game was ever really in doubt"
    about a game won on Monday night). Also names both sides of every
    meeting this season."""
    for side in (mu["away"], mu["home"]):
        m = side["manager"]
        for po in side["this_postseason"]:
            g = next(g for g in all_games if g["year"] == year and g["game_type"] == po["round"]
                     and m in (g["away_manager"], g["home_manager"]))
            po["margin"] = round(abs(g["away_score"] - g["home_score"]), 2)
            espn_week = REGULAR_SEASON_WEEKS + int(str(g["week"]).lstrip("P"))
            al = get_manager_lineup(year, espn_week, g["away_manager"])
            hl = get_manager_lineup(year, espn_week, g["home_manager"])
            if not al or not hl:
                continue
            final_date, is_mnf = find_final_game_date(al, hl)
            swing = find_final_game_swing(al, hl, g["away_score"], g["home_score"], final_date, is_mnf)
            if swing:
                before = sorted((swing["away_score_before_final_game"],
                                 swing["home_score_before_final_game"]), reverse=True)
                po["came_from_behind"] = {
                    "trailed_going_into": swing["game_type"],
                    "score_going_into_it": f"{before[0]:.2f}-{before[1]:.2f}",
                    "own_players_in_that_last_game":
                        swing["away_final_game_players" if g["away_manager"] == m
                              else "home_final_game_players"],
                }
            else:
                po["came_from_behind"] = False
    names = {mu["away"]["manager"], mu["home"]["manager"]}
    for g in mu["meetings_this_season"]:
        g["loser"] = next(n for n in names if n != g["winner"])


def fact_errors(text, facts):
    """A second read of a finished write-up against its facts: the list of
    false or unsupported claims as text, or None if there are none."""
    system = (
        "You fact-check a satirical fantasy football write-up against the JSON facts it was "
        "written from. List every claim that contradicts the facts, or states something about "
        "a game, season, result, history or person that the facts do not support. Look hard "
        "at: how games went (close, a blowout, never in doubt, cruised, a comeback); who beat "
        "whom, and who would be owed revenge; first, only, most or never claims; what each "
        "manager wins or loses in the title game, including sentences that treat one result "
        "as certain; and wording that contradicts itself. Obvious jokes, insults and opinions "
        "are fine. Reply with exactly OK if there is nothing wrong; otherwise one line per "
        "error: the quoted words, then what the facts say."
    )
    reply = (call_claude(system, f"Facts:\n{facts}\n\nWrite-up:\n{text}") or "").strip()
    return None if re.fullmatch(r"OK\W*", reply, re.IGNORECASE) else reply


def championship_fact_check(narrative, system, user, label):
    """One correction pass on the championship preview. Any failure keeps
    the draft."""
    errors = fact_errors(narrative, user)
    if not errors:
        print(f"  {label}: fact check found nothing wrong.")
        return narrative
    print(f"  {label}: fact check found:\n{errors}\n  Correcting.")
    fixed = _clean(call_claude(system, f"{user}\n\nYour draft:\n{narrative}\n\nA fact check found "
                               f"these errors:\n{errors}\n\nRewrite the draft with every one of them "
                               "corrected. Change nothing else, keep it the same length, and write "
                               "only the finished text."))
    bad = _unbacked_numbers(fixed or "", user)
    lo, hi, _ = POSTSEASON_ROUND_STYLE["Championship"]
    words = len((fixed or "").split())
    if bad or not lo * 0.9 <= words <= hi * 1.1:
        print(f"WARNING: {label}: correction unusable (numbers {bad}, {words} words); "
              "keeping the draft. READ IT BEFORE PUBLISHING.")
        return narrative
    left = fact_errors(fixed, user)
    if left:
        print(f"WARNING: {label}: still flagged after correction. READ IT BEFORE PUBLISHING:\n{left}")
    return fixed


def championship_instructions(m):
    """The structure for the championship preview: the matchup itself,
    built from facts (season_story, stakes) only this preview gets."""
    r = m["rivalry"]
    angle = RIVALRY_ANGLES[r["angle"]].replace("two wins from", "one win from")
    return (
        "The piece is about the MATCHUP: keep putting the two finalists against each other "
        "rather than writing two separate profiles. Write six to eight paragraphs separated "
        "by blank lines, no headings, covering in whatever order tells the best story: "
        "(1) what is on the line, from `stakes`; (2) their history, from `rivalry`: the "
        "all-time record, this season's meetings, and every previous playoff meeting by year, "
        "round, winner and score, or that this is their first playoff meeting; sell a "
        "rematch_of hard if there is one; (3) each side's season, from season_story; (4) each "
        "side's road through this postseason, from this_postseason, including the top player "
        "in each game and the first-round bye if had_first_round_bye; (5) the case for each "
        "side winning, set head to head: scoring, form and key players; (6) a closing line "
        "that sends it off. Give the two finalists about equal space and never predict a "
        "winner. State each fact once: with this much room, never repeat a stat to fill it. "
        f"The angle is {angle}. Only a manager with a championship title may be called a "
        "giant, titan, heavyweight, champion, dynasty or anything like it. A championship "
        "title already means they reached that championship game: only "
        "championship_game_losses are extra trips. If all_time_meetings is absent, never "
        "state how many times they have met. In `stakes`, a first (first championship, first "
        "manager with that many) may be claimed only where the field is true. Ranks in "
        "season_story are places in the standings (points_rank: in points scored). Player "
        "totals over the season or the last 3 games are TOTALS, never one game's score; only "
        "top_player_in_that_game is a single game. "
        "Say how a playoff game went only from its score, margin and came_from_behind: if "
        "came_from_behind is given, that game was won in the last game of the week, so tell "
        "it that way; never call any game easy, close or never in doubt otherwise. A "
        "first-round bye means they skipped the quarterfinals; it is not a win. Nobody has "
        "won this game yet: anything about a result is an 'if', and it must hold whichever "
        "of the two wins. "
    )


def build_championship_subtitle_prompt(m, narrative, tone):
    """The creative sub-title under the Championship Game heading."""
    a, b = m["away"]["manager"], m["home"]["manager"]
    system = (
        f"{tone}\n\n"
        f"You write the sub-title for a private fantasy football league's championship game "
        f"preview, {a} vs {b}: the line on the fight poster. Three to eight words, clever and "
        "specific to THIS matchup (its history, its stakes or one of the managers), never "
        "generic hype that would fit any final. Use only what the facts and the preview say. "
        "No numbers, counts or tallies of any kind, in digits or spelled out (no 'four-time', "
        "'twice', 'ring number two'; 'first' is fine): a count without its context misleads. "
        "No quotation marks, no markdown, no period at the end, no predicted "
        "winner. If it plays on a past result, be sure who won it: revenge and rematches are "
        "owed to the LOSER. Reply with the sub-title only."
    )
    facts = {"managers": [a, b], "stakes": m.get("stakes"), "rivalry": m.get("rivalry"),
             "meetings_this_season": m.get("meetings_this_season")}
    return system, (f"Facts:\n{json.dumps(facts, indent=2)}\n\nThe preview it sits on top of:\n"
                    f"{narrative or '(not available)'}")


# Counts in a sub-title, spelled out or not. "Four-time loser" (TEST run,
# 2026) meant a 0-4 head-to-head record but read as four lost title games.
# "one" and "first" stay allowed ("one shot", "first ring").
SUBTITLE_COUNT = re.compile(
    r"\d|\b(two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|dozen|twice|thrice|"
    r"double|triple|second|third|fourth|fifth|sixth|\w+-times?|\w+ times)\b", re.IGNORECASE)


def championship_subtitle(m, narrative, tone):
    """The sub-title, or None (the page then shows '<year> Championship')
    if three tries all come back unusable or wrong."""
    system, user = build_championship_subtitle_prompt(m, narrative, tone)
    for _ in range(3):
        text = (_clean(call_claude(system, user)) or "").strip().strip('"\u201c\u201d').rstrip(".").strip()
        if text and "\n" not in text and len(text.split()) <= 10 and not SUBTITLE_COUNT.search(text):
            errors = fact_errors(f"Sub-title of a preview of a game not yet played: {text}", user)
            if not errors:
                return text
            print(f"  Championship sub-title {text!r} failed its fact check: {errors}")
            user += f"\n\nNot this one, it gets the facts wrong: {text!r} ({errors})"
            continue
        print(f"  Championship sub-title unusable ({text!r}).")
        if text:
            user += f"\n\nNot this one, it breaks the rules (three to eight words, no counts): {text!r}"
    return None


def build_postseason_matchup_prompt(m, round_label, flavors, tone, all_games):
    """A playoff game preview, sized up each round."""
    lo, hi, what = POSTSEASON_ROUND_STYLE[round_label]
    a, b = m["away"]["manager"], m["home"]["manager"]
    facts = dict(m)
    facts["round"] = round_label
    facts["all_time_series"] = h2h_text(a, b, all_games)
    for side, mgr in (("away", a), ("home", b)):
        flavor = flavors.get(mgr)
        if flavor and round_label == "Championship":
            # These count finished seasons only, so they contradict the
            # (correct) career counts in `rivalry`.
            flavor = {k: v for k, v in flavor.items() if k not in (
                "complete_seasons_played", "career_playoff_appearances", "career_championships")}
        if flavor:
            facts[side] = dict(facts[side], manager_background=flavor)
    system = (
        f"{tone}\n\n"
        f"You are writing {what} for a private fantasy football league's "
        f"website. Between {lo} and {hi} words — a hard requirement. "
        + (rivalry_instructions(m["rivalry"]) if round_label == "Semifinal" and m.get("rivalry") else "")
        + (championship_instructions(m) if round_label == "Championship" and m.get("rivalry") else "")
        + "Seeds, "
        "records, this season's meeting(s), the all-time series (keep its "
        "record exactly as all_time_series gives it, e.g. 'Jay Nelson leads "
        "1-0', inside a natural sentence; never write 'the series sits at "
        "X leads'), past playoff meetings, recent "
        "scoring, each side's top and hottest player and the win chance from "
        "season scoring are all fair game; pick what makes the best story. "
        "manager_background is real ammunition if present. "
        + POSTSEASON_FACT_RULES
    )
    return system, f"Write the preview:\n{json.dumps(facts, indent=2)}"


def bye_text(note):
    """The one-line bye note (no AI): how past bye teams have done."""
    if not note:
        return None
    n, t, f, w = note["seasons"], note["bye_teams"], note["reached_final"], note["won_title"]
    seasons = f"{n} season{'s' if n != 1 else ''}"
    return (f"The two bye teams skip round one and wait. Since {note['first_year']}, "
            f"bye teams have reached the championship game {f} of {t} times and won the "
            f"title in {w} of {seasons}. The week off is a head start, not a guarantee.")


def generate_postseason(phase, stats, lore, rotation_state, tone):
    """stats["postseason"] for this publication: postseason.py's facts
    plus the AI write-ups. Each write-up fails softly on its own."""
    import postseason
    from ingest_csv import load_roster
    lineups = []
    if PLAYER_LINEUPS_PATH.exists():
        with open(PLAYER_LINEUPS_PATH) as f:
            lineups = json.load(f)
    upcoming = None
    if UPCOMING_MATCHUPS_PATH.exists():
        with open(UPCOMING_MATCHUPS_PATH) as f:
            upcoming = json.load(f)
    data = postseason.build(phase, stats["games"], load_roster(), stats.get("power_rankings"),
                            lineups, upcoming)
    flavors = {}

    def flavor(m):
        if m not in flavors:
            flavors[m] = get_manager_flavor(m, stats, lore, rotation_state)
        return flavors[m]

    for team in data.get("teams", []):
        m = team["story"]["manager"]
        try:
            team["how_we_got_here"] = call_claude_checked(*build_how_we_got_here_prompt(team["story"], tone), f"How We Got Here ({m})", 120)
            print(f"Post-season: How We Got Here written for {m} ({team['story']['label']}).")
        except Exception as e:
            print(f"WARNING: How We Got Here failed for {m}: {e}")
            team["how_we_got_here"] = None
        try:
            team["whos_who"] = call_claude_checked(*build_whos_who_prompt(team["career"], flavor(m), tone), f"Who's Who ({m})", 60)
            print(f"Post-season: Who's Who written for {m}.")
        except Exception as e:
            print(f"WARNING: Who's Who failed for {m}: {e}")
            team["whos_who"] = None
    punishment = last_place_punishment(data["season"])
    for team in data.get("missed", []):
        m = team["story"]["manager"]
        try:
            team["see_you_next_year"] = call_claude_checked(
                *build_see_you_prompt(team["story"], flavor(m), tone, punishment),
                f"See You Next Year ({m})", 100)
            print(f"Post-season: See You Next Year written for {m} ({_ordinal(team['story']['final_rank'])}).")
        except Exception as e:
            print(f"WARNING: See You Next Year failed for {m}: {e}")
            team["see_you_next_year"] = None
    for mu in data["matchups"]:
        a, b = mu["away"]["manager"], mu["home"]["manager"]
        final = data["round"] == "Championship"
        label = f"{data['round']} preview ({a} vs {b})"
        if final:
            try:
                add_game_flow(mu, data["season"], stats["games"])
            except Exception as e:
                print(f"WARNING: {label}: game-flow facts failed: {e}")
        try:
            system, user = build_postseason_matchup_prompt(
                mu, data["round"], {a: flavor(a), b: flavor(b)}, tone, stats["games"])
            mu["narrative"] = call_claude_checked(
                system, user, label, POSTSEASON_ROUND_STYLE[data["round"]][1],
                min_words=POSTSEASON_ROUND_STYLE[data["round"]][0] if final else None)
            if final and mu["narrative"]:
                try:
                    mu["narrative"] = championship_fact_check(mu["narrative"], system, user, label)
                except Exception as e:
                    print(f"WARNING: {label}: fact check failed, keeping the draft: {e}")
            print(f"Post-season: {data['round']} preview written for {a} vs {b}.")
        except Exception as e:
            print(f"WARNING: {data['round']} preview failed for {a} vs {b}: {e}")
            mu["narrative"] = None
    if data["round"] == "Championship" and data["matchups"]:
        try:
            mu = data["matchups"][0]
            data["subtitle"] = championship_subtitle(mu, mu["narrative"], tone)
            print(f"Post-season: championship sub-title: {data['subtitle']!r}.")
        except Exception as e:
            print(f"WARNING: championship sub-title failed: {e}")
    data["bye_text"] = bye_text(data.get("bye_note"))
    return data


# --- This Week in Club History (a flashback callout — deliberately no lore) ---


def get_manager_season_arc(manager, year, all_games, week_of_game):
    """
    Factual trajectory for `manager` in `year`, from the point of view of
    the featured historical game at week_of_game: their record in the
    REST of that regular season, whether they made the playoffs, and how
    far they went if so. Purely computed from the game log — nothing here
    is AI-invented, and the narrative prompt is instructed to build the
    "how it affected each player" story ONLY from these fields.
    """
    season_games = [g for g in all_games if g["year"] == year]
    reg = [g for g in season_games if g["game_type"] == "Regular"]
    wk = int(week_of_game)

    rest_of_season = [g for g in reg if int(g["week"]) > wk
                      and (g["away_manager"] == manager or g["home_manager"] == manager)]
    wins = sum(1 for g in rest_of_season if not g["tie"] and g["winner"] == manager)
    losses = sum(1 for g in rest_of_season if not g["tie"] and g["loser"] == manager)

    playoff_games = [g for g in season_games if g["game_type"] != "Regular"
                     and (g["away_manager"] == manager or g["home_manager"] == manager)]
    made_playoffs = len(playoff_games) > 0
    playoff_result = None
    if made_playoffs:
        order = {"Quarterfinal": 1, "Semifinal": 2, "Championship": 3}
        last_pg = max(playoff_games, key=lambda g: order.get(g["game_type"], 0))
        if last_pg["game_type"] == "Championship":
            playoff_result = "won_championship" if last_pg["winner"] == manager else "lost_championship"
        elif last_pg["game_type"] == "Semifinal":
            playoff_result = "lost_semifinal"
        elif last_pg["game_type"] == "Quarterfinal":
            playoff_result = "lost_quarterfinal"

    arc = {"made_playoffs": made_playoffs}
    if rest_of_season:
        arc["rest_of_season_record_after_this_game"] = f"{wins}-{losses}"
    if playoff_result:
        arc["playoff_result"] = playoff_result
    return arc


def describe_week_in_history_selection(candidate):
    """
    Turns the raw selection_reason code + selection_detail from
    compute_week_in_history (ingest_csv.py) into a plain-English fact the
    model can work from — same pattern as the Honorable Mention
    selection_hook: a real, computed fact handed over ready-made, not
    something left for the model to reconstruct or guess at.
    """
    reason = candidate["selection_reason"]
    d = candidate["selection_detail"]
    week = candidate["week"]

    if reason == "week1_all_time_high_score":
        return (f"{d['manager']}'s {d['score']} points is still the single highest "
                f"score ever recorded in a Week 1 game in league history.")
    if reason == "all_time_top5_score":
        return (f"{d['manager']}'s {d['score']} points that game ranks as the "
                f"#{d['rank']} highest individual score in league history.")
    if reason == "all_time_bottom5_score":
        return (f"{d['manager']}'s {d['score']} points that game ranks as the "
                f"#{d['rank']} lowest individual score in league history.")
    if reason == "all_time_top5_smallest_margin":
        return (f"the {d['margin']}-point margin ranks as the #{d['rank']} "
                f"closest game in league history.")
    if reason == "all_time_top5_largest_margin":
        return (f"the {d['margin']}-point margin ranks as the #{d['rank']} "
                f"largest blowout in league history.")
    if reason == "milestone_5_0_or_0_5":
        record = "5-0" if d["wins"] == 5 else "0-5"
        return (f"this result pushed {d['manager']} to a {record} start "
                f"through 5 weeks that season.")
    if reason == "last_place_two_seasons_ago":
        w, l = d["final_record"]
        return (f"{d['manager']} finished this season dead last at {w}-{l}, and "
                f"this was their Week 10 game that year.")
    if reason == "clinched_playoffs":
        return f"{d['manager']}'s win here clinched their playoff spot that season."
    if reason == "eliminated_playoffs":
        return f"{d['manager']}'s loss here eliminated them from playoff contention that season."
    if reason == "week_smallest_margin":
        return f"this was the closest margin of any Week {week} game in league history."
    return "this game stood out as this week's flashback to league history."


def build_week_in_history_prompt(candidate, all_games, tone):
    """
    "This Week in Club History" — a flashback callout to a game from a
    PRIOR season at the same week number as the current one. Deliberately
    does NOT use manager_lore at all (unlike the recap/Honorable Mention
    prompts) — the story here should come entirely from what actually
    happened in the game and its aftermath, not personality flavor.
    """
    year, week = candidate["year"], candidate["week"]
    away, home = candidate["away_manager"], candidate["home_manager"]
    away_team, home_team = candidate["away_team"], candidate["home_team"]

    context = {
        "year": year, "week": week,
        "away_manager": away, "away_team": away_team, "away_score": candidate["away_score"],
        "home_manager": home, "home_team": home_team, "home_score": candidate["home_score"],
        "margin": candidate["margin"],
        "why_this_game_was_selected": describe_week_in_history_selection(candidate),
        "away_manager_season_arc": get_manager_season_arc(away, year, all_games, week),
        "home_manager_season_arc": get_manager_season_arc(home, year, all_games, week),
    }

    system = (
        "You write a short \"This Week in Club History\" flashback blurb "
        "for a private fantasy football league's website — a group of "
        "40-something guys who have known each other for years and enjoy "
        "busting each other's chops.\n\n"
        f"{tone}\n\n"
        "The write-up must be between 120 and 150 words — a hard "
        "requirement, not a suggestion. Use ONLY the facts given — never "
        "invent player names, stats, plays, or background details beyond "
        "what's provided. Do not use markdown formatting. Do NOT start "
        "with the manager names or a 'ManagerA vs ManagerB:' prefix — "
        "that's shown separately on the page. Do NOT reference, invent, "
        "or speculate about either manager's personality, habits, or any "
        "background/lore trait — this write-up is built ENTIRELY from "
        "the game result and season-arc facts given, nothing else. Open "
        "by working in why_this_game_was_selected as the reason this "
        "particular game is this week's flashback — state it plainly as "
        "a real fact (it is one), not a hedge or guess. Then spend most "
        "of the write-up on what happened to each manager AFTER this "
        "game — this is the actual point of the piece, not the score "
        "itself. away_manager_season_arc and home_manager_season_arc are "
        "each manager's real, verified trajectory for the REST of that "
        "season: rest_of_season_record_after_this_game (their record in "
        "every game that season after this one, if any remained), "
        "made_playoffs (true/false), and playoff_result when they made "
        "it (lost_quarterfinal, lost_semifinal, lost_championship, or "
        "won_championship). Use ONLY these fields to tell each manager's "
        "story — e.g. a manager who made the playoffs and lost in the "
        "semifinal, or one who went on a bad losing streak the rest of "
        "the way and missed the playoffs entirely. If a field is absent "
        "for a manager (e.g. this was their final game of the season, so "
        "there's no rest_of_season_record_after_this_game), don't "
        "mention that angle for them — never invent what \"probably\" "
        "happened. EVERY field is prefixed 'away_' or 'home_' — that "
        "prefix is the ONLY source of truth for which manager it "
        "belongs to; do not swap either manager's outcome to the other "
        "side."
    )
    user = (
        f"Write the \"This Week in Club History\" flashback for this game:\n"
        f"{json.dumps(context, indent=2)}"
    )
    return system, user


def build_gotw_writing_prompt(matchup, tone):
    """Writing ONLY, for a single ALREADY-CHOSEN matchup — no
    selection logic to juggle here, just the same tone/formatting
    rules as the other narrative."""
    system = (
        f"{tone}\n\n"
        "You are writing a short preview of a specific upcoming "
        "fantasy football matchup for a private league's website. "
        "The preview must be between 140 and 160 words — this is a "
        "hard requirement, not a suggestion. Use ONLY the facts "
        "given — never invent player names, projections, stats, or "
        "background details not provided. Do not use markdown "
        "formatting. EVERY field given is prefixed with either "
        "'season_' or 'career_' to show its scope — whenever you "
        "state ANY number from a season_ or career_ field, you MUST "
        "include a matching word in the sentence itself ('this "
        "season', 'career', 'all-time', etc.) so a reader always "
        "knows which scope it's from — never state a number without "
        "that context, especially when a season stat and a career "
        "stat appear near each other in the same sentence. Whenever "
        "you state a point total, always write it as 'X points' or "
        "'X.X points' — never a bare number alone. Points totals "
        "given are SEASON AVERAGES (season_points_avg) — always "
        "describe them as such (e.g. 'averaging X points a game this "
        "season'), never imply it's a season total or a career "
        "figure. If season_points_avg is absent for a manager (this "
        "happens early in a season, when only one game has been "
        "played — a single score isn't a real average yet), do not "
        "reference their scoring average at all; don't estimate one "
        "or call any single-game score an 'average.' Whenever you state a percentage (playoff "
        "probability or anything else), always write it as 'X%' or "
        "'X.X%' — never spell out 'percent' as a word. Win "
        "percentages (career_win_pct or any other win_pct field) are "
        "given as decimals (e.g. 0.6818) — always convert to a "
        "whole-number percentage rounded to ONE decimal and spell "
        "out the words, e.g. 'a 68.2 career winning percentage' — "
        "never write the raw decimal or abbreviate to 'win pct'. "
        "When referring to a manager's standings position, use "
        "natural English word order for whichever sentence shape "
        "you're writing: if the ordinal directly modifies a name or "
        "noun that follows it (attributive), put the ordinal first, "
        "like a compound adjective — e.g. '2nd ranked Brian "
        "Kleinhenz' or 'the 5th ranked squad'. If it follows a "
        "linking verb like 'sits' or 'is' (predicate), put 'ranked' "
        "first and the ordinal after — e.g. 'sits ranked 12th' or "
        "'is ranked 8th', never 'sits 12th ranked'. Never use a bare "
        "number without the word 'ranked' at all, e.g. never 'rank "
        "2' or 'at rank 5'. IMPORTANT: season_luck_factor is the "
        "league's 'Luck Factor' — call it that. A HIGHER (more "
        "positive) value means LUCKIER (more wins than their scoring "
        "earned), and a LOWER (more negative) value means UNLUCKIER "
        "(fewer wins than their scoring earned). The value is already "
        "a percentage (e.g. '+22.1%'): it's how much higher or lower a "
        "manager's actual win percentage is compared to what their "
        "weekly scoring alone would predict. Always write it exactly "
        "as given, as a percentage with its sign — never as a decimal "
        "like 0.221. It says nothing "
        "about how strong their opponents were, so never call it a "
        "hard or easy schedule. If season_luck_factor is absent for a "
        "manager (this happens early in a season, before enough games "
        "have been played for it to mean anything), do not reference "
        "their luck at all — don't estimate or guess at it. NEVER "
        "describe one manager as luckier or unluckier than another "
        "unless their season_luck_factor values differ by at least "
        "15 percentage points (e.g. +22.1% vs +5.0%). If you use the all-time meetings "
        "history, use the h2h_record field for the real record (e.g. "
        "'X leads Y-Z', or 'X leads Y-Z-T' when there's been a "
        "tie — write it exactly as h2h_record gives it) — don't invent details beyond what's given. "
        "If you say which meeting this will be, use upcoming_meeting_label exactly as given — "
        "never work out a meeting number yourself. "
        "If you mention playoff chances or probability for a "
        "manager, you MUST cite both their previous_week_pct and "
        "current_week_pct numbers from their "
        "season_playoff_probability_trend field if present — never a "
        "vague qualitative claim without those two real numbers; if "
        "that field isn't present for a manager, don't speculate "
        "about their playoff chances. Without that field you may "
        "state season_playoff_probability_pct on its own, but never "
        "call it up, down, unchanged or 'from' anything, and never "
        "reuse it as a previous number. If previous_week_pct equals "
        "current_week_pct, say it held steady instead of up or down. "
        "If you reference a manager's "
        "individual top or bottom player performance, frame it as a "
        "dramatic contrast in one sentence — the big performance "
        "overcoming, carrying, or outshining the weak one (or vice "
        "versa) — never as two flat, separate statements. Vary the "
        "verb and the adjective each time rather than reusing the "
        "same phrasing. You MUST start your response with the two "
        "manager names in the exact format 'ManagerA vs ManagerB: ' "
        "(this prefix is required for internal tracking and will be "
        "removed before anyone sees it, so it does not count toward "
        "the word limit or read as part of the preview)."
    )
    user = f"Write the preview for this matchup:\n{json.dumps(matchup, indent=2)}"
    return system, user


def parse_matchup_selection(selection_text, enriched):
    """Parses the selection call's two-line output — the matchup pick
    on line 1, the reasoning on line 2. Returns (matched_matchup_or_None,
    reasoning_text_or_None). Falls back gracefully if the second line
    is missing or the format is slightly off — the reasoning is only
    ever used for the log, so a parsing miss there shouldn't affect
    anything else."""
    if not selection_text:
        return None, None
    lines = [l.strip() for l in selection_text.strip().split("\n") if l.strip()]
    if not lines or " vs " not in lines[0]:
        return None, None

    try:
        a, b = [s.strip() for s in lines[0].split(" vs ", 1)]
    except Exception:
        return None, None

    reasoning = lines[1] if len(lines) > 1 else None

    for m in enriched:
        if {m["away_manager"], m["home_manager"]} == {a, b}:
            return m, reasoning
    return None, reasoning


def parse_and_strip_gotw_prefix(gotw_text, upcoming):
    """The AI is required to prefix its response with 'ManagerA vs
    ManagerB: ' so we can reliably track which matchup it picked (for
    next week's result lookup) — but that prefix is redundant on the
    page itself, since the team-name subtitle already shows this.
    Returns (matchup_info_or_None, display_text_with_prefix_removed).
    Falls back to the original text unchanged if parsing fails, rather
    than losing the narrative over a formatting slip."""
    if not gotw_text or ":" not in gotw_text or " vs " not in gotw_text.split(":", 1)[0]:
        return None, gotw_text
    try:
        header, rest = gotw_text.split(":", 1)
        a, b = [s.strip() for s in header.split(" vs ")]
        valid_managers = {m["away_manager"] for m in upcoming["matchups"]} | \
                          {m["home_manager"] for m in upcoming["matchups"]}
        if a in valid_managers and b in valid_managers:
            matchup_info = {"manager_a": a, "manager_b": b,
                             "week": upcoming.get("week"), "year": upcoming.get("year")}
            return matchup_info, rest.strip()
    except Exception:
        pass
    return None, gotw_text


# --- Callout: last week's featured Game of the Week, actual result --------

def find_last_gotw_pick(old_stats, new_games):
    """The Game of the Week pick made for the week that was just played.
    Normally that's the pick in the before-this-run snapshot, but on a
    re-run of the same week the snapshot's pick is already the one for
    the week AHEAD, so the pick stored as game_of_the_week_last_pick is
    used instead. Only a pick for the latest completed regular-season
    week counts, so an old leftover pick is never reported."""
    regular = [g for g in new_games if g.get("game_type") == "Regular"]
    if not regular:
        return None
    year = max(g["year"] for g in regular)
    played = max(week_num(g["week"]) for g in regular if g["year"] == year)
    recap = (old_stats or {}).get("weekly_recap", {})
    for pick in (recap.get("game_of_the_week_matchup"), recap.get("game_of_the_week_last_pick")):
        if (pick and pick.get("manager_a") and pick.get("manager_b") and pick.get("week")
                and pick.get("year") == year and week_num(pick["week"]) == played):
            return pick
    return None


def callout_last_gotw_result(old_pick, new_games):
    """This one stays sentence-style rather than the name+number card
    format — a head-to-head result genuinely doesn't compress into a
    single headline and number the way the others do. old_pick comes
    from find_last_gotw_pick()."""
    if not old_pick:
        return None
    a, b = old_pick.get("manager_a"), old_pick.get("manager_b")
    year, week = old_pick.get("year"), old_pick.get("week")
    if not all([a, b, year, week]):
        return None

    match = next(
        (g for g in new_games
         if g["year"] == year and week_num(g["week"]) == week_num(week)
         and {g["away_manager"], g["home_manager"]} == {a, b}),
        None,
    )
    if not match:
        return None

    winner = match["winner"] or "Tie"
    return {
        "style": "sentence",
        "label": "LAST WEEK'S PICK",
        "text": (f"{a} vs {b} went to {winner}, "
                 f"{match['away_manager']} {match['away_score']} - "
                 f"{match['home_score']} {match['home_manager']}."),
    }


# --- Callouts: streaks, margin, scores (straightforward data lookups) -----

def callout_streaks(stats):
    cs = stats.get("current_streaks")
    if not cs:
        return None, None

    win_callout = loss_callout = None
    if cs.get("top_current_winning_streaks"):
        top = cs["top_current_winning_streaks"]
        streak = top[0]["win_streak"]
        tied = [e for e in top if e["win_streak"] == streak]
        names = ", ".join(e["manager"] for e in tied)
        win_callout = {
            "style": "card", "label": "Longest Current R/S Winning Streak", "headline": names,
            "value": streak,
            "streak_details": [
                {"manager": e["manager"], "games": e["streak_games"]} for e in tied
            ],
        }
    if cs.get("top_current_losing_streaks"):
        top = cs["top_current_losing_streaks"]
        streak = top[0]["loss_streak"]
        tied = [e for e in top if e["loss_streak"] == streak]
        names = ", ".join(e["manager"] for e in tied)
        loss_callout = {
            "style": "card", "label": "Longest Current R/S Losing Streak", "headline": names,
            "value": streak,
            "streak_details": [
                {"manager": e["manager"], "games": e["streak_games"]} for e in tied
            ],
        }
    return win_callout, loss_callout


def callout_lowest_scoring_team(week_games):
    if not week_games:
        return None
    all_scores = []
    for g in week_games:
        all_scores.append((g["away_manager"], g["away_score"]))
        all_scores.append((g["home_manager"], g["home_score"]))
    manager, score = min(all_scores, key=lambda t: t[1])
    return {
        "style": "card", "label": "ICE COLD", "headline": manager,
        "subtitle": "lowest score this week", "value": score, "unit": "points",
    }


def callout_highest_scoring_player(year, week):
    if not PLAYER_LINEUPS_PATH.exists():
        return None
    with open(PLAYER_LINEUPS_PATH) as f:
        lineups = json.load(f)

    best = None
    for entry in lineups:
        if entry["year"] != str(year) or week_num(entry["week"]) != week_num(week):
            continue
        for p in entry["players"]:
            if not p.get("started"):
                continue
            if best is None or p["points"] > best["points"]:
                best = {"manager": entry["manager"], "player": p["name"],
                        "position": p["position"], "points": p["points"]}
    if best is None:
        return None
    return {
        "style": "card", "label": "Highest Scoring Player", "headline": best["player"],
        "subtitle": f"{best['manager']} · {best['position']}",
        "value": best["points"], "unit": "points",
    }


# --- Current-season highest scorer by week (popup detail data) -----------

def compute_weekly_highest_scoring_players(stats):
    """
    Current season's highest-scoring individual starter for each
    completed regular-season week (1-14), sourced from
    player_lineups.json. This is the week-by-week companion to
    callout_highest_scoring_player() above (which only ever shows the
    most recently completed week) — this covers every week of the
    in-progress season so far, powering that callout's click-through
    detail popup on the Current Season page.

    Deliberately lives HERE rather than in ingest_csv.py: this script
    always runs as its own later pipeline step, after espn_pull.py's
    capture_latest_lineups() has already appended the latest week to
    player_lineups.json. ingest_csv.py runs too early for that to be
    true — it's invoked as a subprocess from the middle of
    espn_pull.py, before capture_latest_lineups() ever executes, so on
    a fresh run (e.g. a TestSite run, where player_lineups.json is
    wiped at the start) it would always compute against a file that
    doesn't have this week's data in it yet, or doesn't exist at all.

    Fails soft, same convention as every other computation here: no
    games yet, no player_lineups.json, or a given week's lineups never
    captured, just means that week (or the whole feature) is omitted
    rather than raising.
    """
    games = stats.get("games", [])
    if not games:
        return None
    current_year = max(g["year"] for g in games)

    season_weeks_played = sorted({
        week_num(g["week"]) for g in games
        if g["year"] == current_year and g["game_type"] == "Regular"
    })
    if not season_weeks_played:
        return None

    if not PLAYER_LINEUPS_PATH.exists():
        return None
    with open(PLAYER_LINEUPS_PATH) as f:
        lineups = json.load(f)

    weeks_out = []
    for wk in season_weeks_played:
        if wk < 1 or wk > 14:
            continue  # regular season only (1-14) — playoffs aren't in scope here
        best = None
        for entry in lineups:
            if entry["year"] != str(current_year) or week_num(entry["week"]) != wk:
                continue
            for p in entry["players"]:
                if not p.get("started"):
                    continue
                if best is None or p["points"] > best["points"]:
                    best = {
                        "week": wk, "manager": entry["manager"],
                        "player": p["name"], "position": p["position"],
                        "points": p["points"],
                    }
        if best is not None:
            weeks_out.append(best)

    if not weeks_out:
        return None

    return {"season": current_year, "weeks": weeks_out}


# --- Current-season lowest scoring team by week (popup detail data) ------

def compute_weekly_lowest_scoring_teams(stats):
    """
    Current season's lowest-scoring team for each completed week,
    playoffs included (quarterfinals = Week 15, semifinals = Week 16,
    championship = Week 17; bracket games only). This is the week-by-week companion to
    callout_lowest_scoring_team() above (which only ever shows the
    most recently completed week) — powers that callout's
    click-through detail popup on the Current Season page.

    Unlike compute_weekly_highest_scoring_players() above, this needs
    no player_lineups.json — team scores are already sitting in every
    game record in stats["games"], which is guaranteed to be complete
    and current by the time this script runs (ingest_csv.py, which
    ingests the raw game log, is always the very first step of the
    pipeline). So there's no pipeline-ordering hazard here; this could
    technically live in ingest_csv.py too, but it stays next to its
    per-week sibling above for consistency.

    Fails soft, same convention as everywhere else here: no games yet
    just means the whole feature is omitted rather than raising.
    """
    games = stats.get("games", [])
    if not games:
        return None
    current_year = max(g["year"] for g in games)

    season_games = [g for g in games if g["year"] == current_year]
    if not season_games:
        return None

    by_week = {}  # week_num -> [(manager, score), ...]
    for g in season_games:
        w = str(g["week"])
        wk = REGULAR_SEASON_WEEKS + int(w[1:]) if w.startswith("P") else int(w)
        by_week.setdefault(wk, []).append((g["away_manager"], g["away_score"]))
        by_week[wk].append((g["home_manager"], g["home_score"]))

    weeks_out = []
    for wk in sorted(by_week.keys()):
        manager, score = min(by_week[wk], key=lambda t: t[1])
        weeks_out.append({"week": wk, "manager": manager, "score": score})

    if not weeks_out:
        return None

    return {"season": current_year, "weeks": weeks_out}


# --- "Welcome to the Record Books" section ---------------------------------

RECORD_BOOKS_LABELS = {
    "top_avg": "Top 10 R/S Season Average",
    "bottom_avg": "Bottom 10 R/S Season Average",
    "top_game_score": "Top 15 R/S Game Score",
    "bottom_game_score": "Bottom 15 R/S Game Score",
    "top_playoff_score": "Top 5 Playoff Game Score",
    "bottom_playoff_score": "Bottom 5 Playoff Game Score",
    "top_win_streak": "Top 5 R/S Winning Streak",
    "top_loss_streak": "Top 5 R/S Losing Streak",
    "top_over100_streak": "Top 5 R/S Streak Over 100",
    "top_under100_streak": "Top 5 R/S Streak Under 100",
    "25th_win": "25th Career Victory",
    "25th_loss": "25th Career Defeat",
}


def build_record_books_entries(week_games, week, year, stats):
    """
    "Welcome to the Record Books": every Record Books table a manager
    touched during the most recently completed regular-season week —
    landing anywhere in the Top 15 / Bottom 15 all-time R/S game
    scores; breaking into or moving on the Top 5 R/S win, loss,
    over-100 and under-100 streaks (only when the streak's rank or tie
    changes); after Week 14 only, this season's final averages on the
    Top 10 / Bottom 10 season averages; a playoff score
    in the Top 5 / Bottom 5 (playoff weeks); or crossing the
    25th-career-win/loss milestone. Returns a list of
    entries (empty if nothing happened this week) — the frontend only
    shows this section at all when the list is non-empty.

    Deliberately keyed on identity (did THIS week's game/streak-ending
    game/milestone-game land in the list) rather than "is this the
    new #1": this fires any time a game from this week lands anywhere
    in a Top 15 / Top 5 list, so e.g. the 9th-highest game ever still
    gets its moment. Every
    leaderboard checked here is a small, fixed-size list (top_regular_
    season_games etc. are already capped at 15/5 by ingest_csv.py),
    so this is cheap even run every single week.

    Scoped to the most recently completed REGULAR SEASON week only —
    same convention as every other weekly callout on this page (which
    all key off get_week_games(), itself Regular-season-only). A
    milestone reached during a playoff game won't show up here, same
    as it wouldn't trigger any other weekly recap content either.
    """
    if not week_games:
        return []

    records = stats.get("records", {})
    entries = []

    def tie_ranks(rows, value_key):
        # Competition-style ranking, matching tieAwareRanks() in
        # records.js: a row whose value equals the row above it shares
        # that row's rank (so 6, 6, 6 at positions 3-5 all rank 3rd).
        # Also returns how many rows on the leaderboard share each
        # value, so the frontend can say "tied for" even when only one
        # of the tied managers did it this week.
        ranks = []
        last_value, last_rank = None, None
        for i, row in enumerate(rows):
            val = row.get(value_key)
            if i == 0 or val != last_value:
                last_value, last_rank = val, i + 1
            ranks.append(last_rank)
        counts = Counter(row.get(value_key) for row in rows)
        return ranks, [counts[row.get(value_key)] for row in rows]

    def check_game_score_list(list_key, kind):
        rows = records.get(list_key) or []
        ranks, tied_counts = tie_ranks(rows, "score")
        for i, e in enumerate(rows):
            if e.get("year") == year and week_num(e.get("week")) == week_num(week):
                entries.append({
                    "kind": kind, "manager": e["manager"], "team_name": e.get("team_name"),
                    "value": e["score"], "rank": ranks[i], "tied_count": tied_counts[i],
                })

    check_game_score_list("top_regular_season_games", "top_game_score")
    check_game_score_list("bottom_regular_season_games", "bottom_game_score")

    def check_streak_list(list_key, kind):
        rows = records.get(list_key) or []
        ranks, tied_counts = tie_ranks(rows, "streak")
        for i, e in enumerate(rows):
            end_week = e.get("end_week")
            if e.get("end_year") == year and end_week is not None and week_num(end_week) == week_num(week):
                # Only when its place on the board changed: new to the
                # list, a new rank, or gaining/losing a tie. A streak that
                # grows but keeps its place (3rd -> 3rd) isn't mentioned.
                # rank_last_week comes from ingest_csv.py; if it's missing
                # entirely (older data), mention it as before.
                if ("rank_last_week" in e and e["rank_last_week"]
                        == {"rank": ranks[i], "tied": tied_counts[i] > 1}):
                    continue
                entries.append({
                    "kind": kind, "manager": e["manager"], "team_name": e.get("team_name"),
                    "value": e["streak"], "rank": ranks[i], "tied_count": tied_counts[i],
                })

    check_streak_list("top_winning_streaks", "top_win_streak")
    check_streak_list("top_losing_streaks", "top_loss_streak")
    check_streak_list("top_over100_streaks", "top_over100_streak")
    check_streak_list("top_under100_streaks", "top_under100_streak")

    def check_season_avg(list_key, kind):
        # A season average changes every week, so it's only mentioned
        # once it's final: the week the Week 14 results are in. Every
        # entry from this season on the list is mentioned then.
        if week_num(week) != REGULAR_SEASON_WEEKS:
            return
        rows = records.get(list_key) or []
        ranks, tied_counts = tie_ranks(rows, "avg_score")
        for i, e in enumerate(rows):
            if e.get("year") == year:
                entries.append({
                    "kind": kind, "manager": e["manager"], "team_name": None,
                    "value": e["avg_score"], "rank": ranks[i], "tied_count": tied_counts[i],
                    "year": year,
                })

    check_season_avg("top_avg_regular_season", "top_avg")
    check_season_avg("bottom_avg_regular_season", "bottom_avg")

    # Playoff game scores: the most recent playoff week, while the
    # playoffs are the latest games on record.
    games = stats.get("games", [])
    season_all = [g for g in games if g["year"] == year]
    if season_all:
        def order(w):
            w = str(w)
            return 100 + int(w[1:]) if w.startswith("P") else int(w) if w.isdigit() else 0
        latest = max(season_all, key=lambda g: order(g["week"]))
        if latest["game_type"] != "Regular":
            po_week = str(latest["week"])
            for list_key, kind in (("top_playoff_games", "top_playoff_score"),
                                   ("bottom_playoff_games", "bottom_playoff_score")):
                rows = records.get(list_key) or []
                ranks, tied_counts = tie_ranks(rows, "score")
                for i, e in enumerate(rows):
                    if e.get("year") == year and str(e.get("week")) == po_week:
                        entries.append({
                            "kind": kind, "manager": e["manager"], "team_name": e.get("team_name"),
                            "value": e["score"], "rank": ranks[i], "tied_count": tied_counts[i],
                        })

    def check_milestone(list_key, kind):
        rows = records.get(list_key) or []
        ranks, tied_counts = tie_ranks(rows, "games")
        for i, e in enumerate(rows):
            if e.get("year") == year and week_num(e.get("week")) == week_num(week):
                entries.append({
                    "kind": kind, "manager": e["manager"], "team_name": e.get("team_name"),
                    "value": e.get("games"), "rank": ranks[i], "tied_count": tied_counts[i],
                })

    check_milestone("fastest_to_25_wins", "25th_win")
    check_milestone("fastest_to_25_losses", "25th_loss")

    return entries


# --- Final-week Impact Game: the result that moved the playoff field ---

FINAL_REGULAR_WEEK = 14
IMPACT_PLAYOFF_SPOTS = 6
IMPACT_BYE_SPOTS = 2  # seeds 1-2 get a first-round bye (playoff_paths.BYE_SPOTS)


def _names(people):
    people = list(people)
    return people[0] if len(people) == 1 else ", ".join(people[:-1]) + f" and {people[-1]}"


def playoff_impact(stats, week, year):
    """For each game of the final regular-season week: flip its result
    (winner and loser swap, every score stays the same) and count the
    managers whose playoff picture changes: making or missing the
    playoffs, or a different seed. Returns {frozenset(managers):
    {"count", "sentence", "explanation"}}."""
    from ingest_csv import rank_season_games
    games = stats.get("games", [])
    season = [g for g in games if g["year"] == year and g["game_type"] == "Regular"]
    roster = sorted({g[f"{side}_manager"] for g in season for side in ("away", "home")})

    def seeds(season_games):
        top = rank_season_games(season_games, roster)[:IMPACT_PLAYOFF_SPOTS]
        return {r["manager"]: i + 1 for i, r in enumerate(top)}

    actual = seeds(season)
    out = {}
    for g in season:
        if week_num(g["week"]) != week or g["tie"]:
            continue
        flipped = dict(g, winner=g["loser"], loser=g["winner"])
        alt = seeds([flipped if x is g else x for x in season])
        changes = []
        # Order: who'd get in, who'd drop out, then seed moves by actual seed.
        for m in sorted(set(alt) - set(actual), key=alt.get):
            changes.append(f"{m} would have made the playoffs as the {_ordinal(alt[m])} seed")
        for m in sorted(set(actual) - set(alt), key=actual.get):
            changes.append(f"{m} would have missed the playoffs instead of being the "
                           f"{_ordinal(actual[m])} seed")
        for m in sorted(set(actual) & set(alt), key=actual.get):
            if actual[m] != alt[m]:
                changes.append(f"{m} would have been the {_ordinal(alt[m])} seed "
                               f"instead of the {_ordinal(actual[m])}")
        # What the real result did, for the same people: the story the
        # recap leads with (the what-ifs alone read like a spreadsheet).
        def status(m, seed_map):
            if m not in seed_map:
                return "missed the playoffs"
            bye = " with a first-round bye" if seed_map[m] <= IMPACT_BYE_SPOTS else ""
            return f"made the playoffs as the {_ordinal(seed_map[m])} seed{bye}"
        affected = [m for m in roster if (m in actual) != (m in alt) or actual.get(m) != alt.get(m)]
        players = [g["winner"], g["loser"]]
        ordered = players + sorted((m for m in affected if m not in players), key=lambda m: actual.get(m, 99))
        actual_result = "; ".join(f"{m} {status(m, actual)}" for m in ordered) + "."

        def seed_words(n):
            bye = " with a first-round bye" if n <= IMPACT_BYE_SPOTS else ""
            return f"the {_ordinal(n)} seed{bye}"

        def effect(m):
            # Spelled out with direction, so the write-up can't turn "cost
            # the 1 seed, kept the bye" into "bumped up to 2 and lost the bye".
            a, b = actual.get(m), alt.get(m)
            if a and not b:
                return f"{m}: this result put {m} in the playoffs as {seed_words(a)}; the other result would have left {m} out."
            if b and not a:
                return f"{m}: this result knocked {m} out of the playoffs; the other result would have made {m} {seed_words(b)}."
            move = "up" if a < b else "down"
            line = f"{m}: this result moved {m} {move} from the {_ordinal(b)} seed to the {_ordinal(a)} seed"
            ab, bb = a <= IMPACT_BYE_SPOTS, b <= IMPACT_BYE_SPOTS
            if ab and bb:
                line += f"; {m} has a first-round bye either way, so the bye was not at stake for {m}"
            elif ab:
                line += f", which gave {m} a first-round bye"
            elif bb:
                line += f", which cost {m} a first-round bye"
            return line + "."
        what_this_result_did = [effect(m) for m in ordered if m in affected]
        count = len(changes)
        sentence = f"The result of this game impacted {count} people's playoffs."
        if count:
            explanation = (f"Had {g['loser']} beaten {g['winner']} instead, "
                           + "; ".join(changes) + ".")
        else:
            explanation = "The other result would not have changed who made the playoffs or any seed."
        out[frozenset((g["away_manager"], g["home_manager"]))] = {
            "count": count, "sentence": sentence, "explanation": explanation,
            "actual_result": actual_result,
            "what_this_result_did": what_this_result_did,
        }
    return out


# --- Main ---------------------------------------------------------------

def main():
    if not STATS_PATH.exists():
        print("No stats.json found — skipping recap generation.")
        return

    with open(STATS_PATH) as f:
        stats = json.load(f)

    old_stats = None
    if STATS_SNAPSHOT_PATH.exists():
        with open(STATS_SNAPSHOT_PATH) as f:
            old_stats = json.load(f)

    criteria = load_recap_criteria()
    lore = load_manager_lore()
    rotation_state = load_lore_rotation_state()
    tone = load_narrative_tone()
    week_games, week, year = get_week_games(stats)
    playoff_round = (PLAYOFF_RECAP_ROUNDS.get(determine_recap_phase(stats.get("games", []), year))
                     if year else None)
    playoff_recaps = None
    if playoff_round:
        try:
            playoff_recaps = generate_playoff_recaps(playoff_round, year, stats, lore, old_stats,
                                                     tone, rotation_state)
        except Exception as e:
            print(f"WARNING: {playoff_round} recaps failed: {e}")

    recap_text = None
    recap_away_team = recap_home_team = None
    honorable_mention_text = None
    honorable_mention_away_team = honorable_mention_home_team = None
    honorable_mention_away_manager = honorable_mention_home_manager = None
    honorable_mention_away_score = honorable_mention_home_score = None
    honorable_mention_week = None
    gotw_text = None
    gotw_matchup = None
    gotw_away_team = gotw_home_team = None

    # --- Previous Weekend Recap: always the closest game ---
    closest_game = None
    try:
        if playoff_round:
            print(f"{playoff_round}s just played: every game gets a recap; no Impact Game.")
        elif week_games:
            impact = None
            impacts = {}
            if week == FINAL_REGULAR_WEEK:
                try:
                    impacts = playoff_impact(stats, week, year)
                except Exception as e:
                    print(f"WARNING: playoff impact check failed, using the closest game: {e}")
            key = lambda g: frozenset((g["away_manager"], g["home_manager"]))
            if impacts:
                # Final week: the result that moved the most people in or out
                # of the playoffs; a tie goes to the closest game.
                for g in week_games:
                    i = impacts.get(key(g), {"count": 0})
                    print(f"  Playoff impact: {g['away_manager']} vs {g['home_manager']}: "
                          f"{i['count']} people (margin {g['margin']}).")
                closest_game = min(week_games, key=lambda g: (-impacts.get(key(g), {"count": 0})["count"], g["margin"]))
                impact = impacts.get(key(closest_game))
                if impact and impact["count"]:
                    print(f"Impact Game selected: {closest_game['away_manager']} vs {closest_game['home_manager']}.")
                    print(f"Reason: its result changed the playoffs or seeding for {impact['count']} people "
                          f"(most this week; ties go to the closest game). {impact['explanation']}")
                else:
                    impact = None
                    print(f"Impact Game selected: {closest_game['away_manager']} vs {closest_game['home_manager']}.")
                    print("Reason: no result changed the playoff field, so the closest game.")
            else:
                closest_game = min(week_games, key=lambda g: g["margin"])
                tied = [g for g in week_games if g["margin"] == closest_game["margin"]]
                others = sorted(g["margin"] for g in week_games if g is not closest_game)
                print(f"Impact Game selected: {closest_game['away_manager']} vs {closest_game['home_manager']}.")
                print(f"Reason: closest final margin of week {week} "
                      f"({closest_game['margin']} pts; next closest "
                      f"{others[0] if others else 'n/a'} pts)"
                      + (f"; tied with {len(tied) - 1} other game(s), first in schedule order wins"
                         if len(tied) > 1 else "") + ".")
            system, user, recap_away_team, recap_home_team = build_recap_prompt(
                closest_game, week, year, stats, lore, old_stats, tone, rotation_state, impact
            )
            recap_text = fix_meeting_count(call_claude(system, user), closest_game["all_time_meetings"])
            if impact and recap_text and impact["sentence"] not in recap_text:
                # The required sentence is the point of the pick: never lose it.
                recap_text = f"{impact['sentence']} {impact['explanation']} {recap_text}"
            print("Generated Previous Weekend Recap.")
        else:
            print("No completed games found — skipping recap.")
    except Exception as e:
        print(f"WARNING: recap generation failed: {e}")

    # Selection priority across the three narrative sections, so the
    # page touches six different managers rather than repeating anyone:
    # Impact Game (above) has no constraint and always wins first pick.
    # Game of the Week goes next, avoiding Impact Game's two managers.
    # Honorable Mention goes last, avoiding both Impact Game's AND Game
    # of the Week's managers. This is why Game of the Week now runs
    # BEFORE Honorable Mention, even though it prints/displays after it
    # on the page — selection order and display order are different
    # things.
    impact_game_managers = set()
    if closest_game:
        impact_game_managers = {closest_game["away_manager"], closest_game["home_manager"]}

    # After Week 14 and through the semifinals, the Post-Season section
    # replaces Game of the Week.
    postseason_phase = None
    if year:
        phase = determine_recap_phase(stats.get("games", []), year)
        postseason_phase = phase if phase in ("week14_done", "qf_done", "sf_done") else None
    postseason_data = None
    if postseason_phase:
        try:
            postseason_data = generate_postseason(postseason_phase, stats, lore, rotation_state, tone)
        except Exception as e:
            print(f"WARNING: Post-Season section failed: {e}")

    # Points Champion: under the Impact Game, once the regular season ends.
    points_champion_data = None
    if postseason_phase == "week14_done":
        try:
            import postseason
            points_champion_data = postseason.points_champion(stats["games"], year)
            points_champion_data["text"] = call_claude_checked(
                *build_points_champion_prompt(points_champion_data["facts"], tone),
                f"Points Champion ({points_champion_data['manager']})", 150)
            print(f"Points Champion written for {points_champion_data['manager']}.")
        except Exception as e:
            print(f"WARNING: Points Champion section failed: {e}")

    # --- Game of the Week: two separate calls, selection then writing ---
    # Splitting this into two focused calls (rather than one call doing
    # both) keeps each call's reasoning burden small, which is what
    # actually fixes the timeout/max_tokens failures — a single call
    # juggling "compare 6 matchups against criteria" AND "write 100
    # words following a dozen style rules" was consistently the
    # slowest, least reliable part of this whole pipeline.
    upcoming = None
    gotw_managers = set()
    try:
        if postseason_phase:
            print(f"Post-season ({postseason_phase}): no Game of the Week; the Post-Season section replaces it.")
        elif UPCOMING_MATCHUPS_PATH.exists():
            with open(UPCOMING_MATCHUPS_PATH) as f:
                upcoming = json.load(f)
            enriched = build_enriched_matchups(upcoming, stats, lore, old_stats, rotation_state)

            # Avoid repeating an Impact Game manager here too, if at all
            # possible — but never let this filter leave zero candidates;
            # showing a repeat manager beats skipping Game of the Week.
            gotw_filter_note = "no Impact Game managers to exclude"
            if enriched and impact_game_managers:
                narrowed = [m for m in enriched
                           if m.get("away_manager") not in impact_game_managers
                           and m.get("home_manager") not in impact_game_managers]
                if narrowed:
                    gotw_filter_note = (f"{len(narrowed)} of {len(enriched)} matchups eligible "
                                        f"after excluding Impact Game managers")
                    enriched = narrowed
                else:
                    gotw_filter_note = ("every matchup involves an Impact Game manager, "
                                        "so the exclusion was waived")

            if enriched:
                week_criteria = get_criteria_for_week(criteria, "game_of_the_week", upcoming.get("week"))

                # Call 1: selection only.
                selection_enriched = add_selection_only_context(enriched, stats)
                sel_system, sel_user = build_matchup_selection_prompt(selection_enriched, week_criteria)
                # No small max_tokens here: the model thinks by default and
                # its thinking counts against max_tokens, so a 1500 cap could
                # be spent entirely on thinking and return no text at all
                # (TEST run 2026-10-06: stop_reason='max_tokens'). The cap is
                # only a ceiling; a normal selection uses a fraction of it.
                try:
                    selection_text = call_claude(sel_system, sel_user)
                    chosen, selection_reasoning = parse_matchup_selection(selection_text, enriched)
                except Exception as e:
                    # Selection failing shouldn't cost the week its Game of
                    # the Week: fall through to the first-matchup fallback.
                    print(f"WARNING: Game of the Week selection failed: {e}")
                    selection_text, chosen, selection_reasoning = None, None, None

                if chosen is None:
                    print(f"WARNING: couldn't parse a valid selection from: {selection_text!r} — "
                          f"falling back to the first matchup.")
                    chosen = enriched[0]
                    selection_reasoning = "fallback: AI selection failed, used the first eligible matchup"

                gotw_away_team, gotw_home_team = chosen.get("away_team"), chosen.get("home_team")
                gotw_matchup = {
                    "manager_a": chosen["away_manager"], "manager_b": chosen["home_manager"],
                    "week": upcoming.get("week"), "year": upcoming.get("year"),
                }
                gotw_managers = {chosen["away_manager"], chosen["home_manager"]}
                print(f"Game of the Week selected: {chosen['away_manager']} vs {chosen['home_manager']}.")
                print(f"Reason: week {upcoming.get('week')} criteria "
                      f"({gotw_filter_note}): {selection_reasoning or '(no reasoning line returned)'}")

                # Call 2: writing only, about the one already-chosen matchup.
                write_system, write_user = build_gotw_writing_prompt(chosen, tone)
                raw_gotw_text = call_claude(write_system, write_user)
                _, gotw_text = parse_and_strip_gotw_prefix(raw_gotw_text, upcoming)
                print("Game of the Week write-up generated.")
            else:
                print("No upcoming matchups available — skipping Game of the Week.")
        else:
            print("No upcoming_matchups.json found — skipping Game of the Week.")
    except Exception as e:
        print(f"WARNING: Game of the Week generation failed: {e}")

    # --- Honorable Mention: a second featured game, distinct from the
    # Impact Game AND from Game of the Week's managers (see the
    # selection-priority note above). Selection is fully deterministic
    # (find_honorable_mention) — only the write-up itself is AI.
    try:
        if week_games and closest_game and week == FINAL_REGULAR_WEEK:
            print("Honorable Mention skipped: final regular-season week.")
        elif week_games and closest_game:
            excluded_managers = impact_game_managers | gotw_managers
            hm_game, hm_reason, hm_blowout_detail = find_honorable_mention(
                week_games, closest_game, stats, excluded_managers
            )
            if hm_game:
                honorable_mention_week = week  # deterministic — known regardless of whether the AI call below succeeds
                honorable_mention_away_manager = hm_game["away_manager"]
                honorable_mention_home_manager = hm_game["home_manager"]
                honorable_mention_away_score = hm_game["away_score"]
                honorable_mention_home_score = hm_game["home_score"]
                hm_system, hm_user, honorable_mention_away_team, honorable_mention_home_team = build_honorable_mention_prompt(
                    hm_game, week, year, stats, lore, old_stats, tone, hm_reason, hm_blowout_detail, rotation_state,
                    week_games
                )
                ranks = standings_ranks(stats)
                a, h = hm_game["away_manager"], hm_game["home_manager"]
                matchup = f"{describe_rank(ranks, a)} vs {describe_rank(ranks, h)}"
                if hm_reason == "top6_matchup":
                    why = f"tier 1, closest top-6 vs top-6 game: {matchup}, margin {hm_game['margin']} pts"
                elif hm_reason == "next_closest_margin":
                    why = (f"tier 2, no top-6 vs top-6 game; {_margin_place(hm_game, week_games)}-closest "
                           f"margin of the week, {hm_game['margin']} pts (under 15): {matchup}")
                else:
                    flags = [k for k, v in (hm_blowout_detail or {}).items() if v]
                    why = (f"tier 3, no other game within 15 pts; {_blowout_place(hm_game, week_games)}, "
                           f"{hm_game['margin']} pts: {matchup}"
                           + (f" [{', '.join(flags)}]" if flags else ""))
                if {a, h} & excluded_managers:
                    why += "; manager exclusion waived (no game left without a featured manager)"
                print(f"Honorable Mention selected: {a} vs {h}.")
                print(f"Reason: {why}.")
                honorable_mention_text = fix_meeting_count(call_claude(hm_system, hm_user),
                                                           hm_game["all_time_meetings"])
                print("Generated Honorable Mention.")
            else:
                print("Only one game this week — no separate Honorable Mention possible.")
    except Exception as e:
        print(f"WARNING: Honorable Mention generation failed: {e}")

    # --- Callouts: each independent, each fails softly on its own ---
    try:
        last_gotw_pick = find_last_gotw_pick(old_stats, stats.get("games", []))
    except Exception as e:
        print(f"WARNING: couldn't find last week's Game of the Week pick: {e}")
        last_gotw_pick = None

    callouts = {}
    try:
        callouts["last_gotw_result"] = callout_last_gotw_result(last_gotw_pick, stats.get("games", []))
    except Exception as e:
        print(f"WARNING: last_gotw_result callout failed: {e}")

    try:
        win_streak, loss_streak = callout_streaks(stats)
        callouts["longest_win_streak"] = win_streak
        callouts["longest_loss_streak"] = loss_streak
    except Exception as e:
        print(f"WARNING: streak callouts failed: {e}")

    try:
        callouts["lowest_scoring_team"] = callout_lowest_scoring_team(week_games)
    except Exception as e:
        print(f"WARNING: lowest_scoring_team callout failed: {e}")

    try:
        callouts["highest_scoring_player"] = callout_highest_scoring_player(year, week) if week else None
    except Exception as e:
        print(f"WARNING: highest_scoring_player callout failed: {e}")

    try:
        current_highest_scoring_players = compute_weekly_highest_scoring_players(stats)
    except Exception as e:
        print(f"WARNING: current_highest_scoring_players computation failed: {e}")
        current_highest_scoring_players = None

    try:
        current_lowest_scoring_teams = compute_weekly_lowest_scoring_teams(stats)
    except Exception as e:
        print(f"WARNING: current_lowest_scoring_teams computation failed: {e}")
        current_lowest_scoring_teams = None

    try:
        record_books_entries = build_record_books_entries(week_games, week, year, stats)
    except Exception as e:
        print(f"WARNING: record_books_entries computation failed: {e}")
        record_books_entries = []

    # Playoff weeks: everything above keys off Week 14 (get_week_games is
    # regular-season only), so it would repeat last week. Keep just the
    # round's lowest score (Ice Cold) and its all-time playoff-score
    # Record Books entries (Top 5 / Bottom 5 playoff games).
    if playoff_round:
        round_games = [g for g in stats["games"]
                       if g["year"] == year and g["game_type"] == playoff_round]
        try:
            callouts = {"lowest_scoring_team": callout_lowest_scoring_team(round_games)}
        except Exception as e:
            print(f"WARNING: {playoff_round} Ice Cold callout failed: {e}")
            callouts = {}
        record_books_entries = [e for e in record_books_entries
                                if e["kind"] in ("top_playoff_score", "bottom_playoff_score")]
        print(f"{playoff_round}s: Ice Cold only; Record Books limited to playoff scores "
              f"({len(record_books_entries)} entries).")

    # "This Week in Club History" — ingest_csv.py already picked the game
    # (stats["week_in_history"]); here we just write its narrative. No
    # lore is used for this one, by design (see build_week_in_history_prompt).
    week_in_history_narrative = None
    week_in_history = stats.get("week_in_history")
    if week_in_history:
        try:
            print(f"Club History selected: {week_in_history['year']} week {week_in_history['week']}, "
                  f"{week_in_history['away_manager']} vs {week_in_history['home_manager']} "
                  f"({week_in_history['away_score']}-{week_in_history['home_score']}).")
            print(f"Reason: {week_in_history['selection_reason']}: "
                  f"{describe_week_in_history_selection(week_in_history)}")
        except Exception as e:
            print(f"WARNING: couldn't describe the Club History pick: {e}")
        try:
            wih_system, wih_user = build_week_in_history_prompt(week_in_history, stats["games"], tone)
            week_in_history_narrative = call_claude(wih_system, wih_user)
            week_in_history["narrative"] = week_in_history_narrative
        except Exception as e:
            print(f"WARNING: This Week in Club History narrative failed: {e}")
            week_in_history["narrative"] = None
    else:
        print("No Club History game selected this week (ingest_csv.py found no candidate).")

    if (recap_text is None and gotw_text is None and postseason_data is None
            and not playoff_recaps
            and points_champion_data is None
            and not any(callouts.values())
            and current_highest_scoring_players is None
            and current_lowest_scoring_teams is None
            and not record_books_entries
            and week_in_history_narrative is None):
        print("Nothing generated this run — leaving stats.json untouched.")
        return

    box_scores = []
    if week_games:
        for g in week_games:
            if g["away_score"] >= g["home_score"]:
                winner_team, winner_score = g["away_team"], g["away_score"]
                loser_team, loser_score = g["home_team"], g["home_score"]
                winner_mgr, loser_mgr = g["away_manager"], g["home_manager"]
            else:
                winner_team, winner_score = g["home_team"], g["home_score"]
                loser_team, loser_score = g["away_team"], g["away_score"]
                winner_mgr, loser_mgr = g["home_manager"], g["away_manager"]
            box_scores.append({
                "winner_team": winner_team, "winner_score": winner_score, "winner_manager": winner_mgr,
                "loser_team": loser_team, "loser_score": loser_score, "loser_manager": loser_mgr,
            })

    stats["weekly_recap"] = {
        "previous_weekend": recap_text,
        "previous_weekend_week": week if week_games else None,
        "previous_weekend_away_team": recap_away_team,
        "previous_weekend_home_team": recap_home_team,
        "honorable_mention": honorable_mention_text,
        "honorable_mention_week": honorable_mention_week,
        "honorable_mention_away_team": honorable_mention_away_team,
        "honorable_mention_home_team": honorable_mention_home_team,
        "honorable_mention_away_manager": honorable_mention_away_manager,
        "honorable_mention_home_manager": honorable_mention_home_manager,
        "honorable_mention_away_score": honorable_mention_away_score,
        "honorable_mention_home_score": honorable_mention_home_score,
        "box_scores": box_scores,
        "playoff_round": playoff_round,
        "playoff_recaps": playoff_recaps,
        "game_of_the_week": gotw_text,
        "game_of_the_week_week": upcoming.get("week") if upcoming else None,
        "game_of_the_week_matchup": gotw_matchup,  # structured, for next week's result lookup
        "game_of_the_week_last_pick": last_gotw_pick,  # the pick for the week just played; survives a re-run
        "game_of_the_week_away_team": gotw_away_team,
        "game_of_the_week_home_team": gotw_home_team,
        "callouts": callouts,
        "record_books_entries": record_books_entries,
    }
    if postseason_data:
        stats["postseason"] = postseason_data
    else:
        stats.pop("postseason", None)
    if points_champion_data:
        stats["points_champion"] = points_champion_data
    else:
        stats.pop("points_champion", None)
    stats["current_highest_scoring_players"] = current_highest_scoring_players
    stats["current_lowest_scoring_teams"] = current_lowest_scoring_teams
    with open(STATS_PATH, "w") as f:
        json.dump(stats, f, indent=2)
    print(f"Saved recap content to {STATS_PATH}.")

    # Only persist rotation progress once content actually got written —
    # if the early "Nothing generated this run" return fired above, any
    # picks made along the way were never shown to anyone and should be
    # discarded, not counted against the rotation.
    save_lore_rotation_state(rotation_state)
    print(f"Saved lore rotation state to {LORE_ROTATION_STATE_PATH}.")


if __name__ == "__main__":
    main()
