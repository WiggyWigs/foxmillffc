"""
Post-Season section facts for the Current Season page, from the
publication after Week 14 through the one after the semifinals. Every
number here comes from the game log; generate_recap.py hands these facts
to the AI write-ups and stores them with the narratives in
stats.json["postseason"].

  - phase: "week14_done" (round 1 ahead), "qf_done" (semifinals ahead) or
    "sf_done" (championship ahead), from the latest completed week.
  - teams (round 1 only): every playoff team's "How we got here" facts,
    with a story label picked by rule, and its "Who's who" career facts.
  - matchups: the coming round's games. The pairings come from ESPN's
    upcoming matchups when they're there, otherwise from the fixed
    bracket (3 v 6 and 4 v 5; then 1 v the 4/5 winner, 2 v the 3/6
    winner; then the two semifinal winners).
  - bye_note (round 1 only): how past bye teams have done, nobody named.

Seeds are the final regular-season standings (rank_season_games, same
tiebreakers as the site). Imported by generate_recap.py; writes nothing.
"""

import statistics
from collections import defaultdict
from itertools import combinations

from ingest_csv import (rank_season_games, compute_clinched_playoffs, _week_sort_key,
                        PLAYOFF_SPOTS, REGULAR_SEASON_GAMES)
import playoff_paths

BYE_SPOTS = playoff_paths.BYE_SPOTS
ROUND_LABELS = {"week14_done": "Quarterfinal", "qf_done": "Semifinal", "sf_done": "Championship"}
EXACT_CLINCH_GAMES = 18   # exact clinch math only when this few games remain (2^18 cases)


def _side(g, m):
    """(own score, opponent, opponent score, result W/L/T) for m in game g."""
    if g["away_manager"] == m:
        own, opp, opp_score = g["away_score"], g["home_manager"], g["home_score"]
    else:
        own, opp, opp_score = g["home_score"], g["away_manager"], g["away_score"]
    res = "T" if g["tie"] else ("W" if g["winner"] == m else "L")
    return own, opp, opp_score, res


def _record(results):
    w, l, t = results.count("W"), results.count("L"), results.count("T")
    return f"{w}-{l}" + (f"-{t}" if t else "")


def _longest(results, kind):
    best = run = 0
    for r in results:
        run = run + 1 if r == kind else 0
        best = max(best, run)
    return best


def _score(a, b):
    """A game score, high score first ("117.76-72.60"), whoever it's about."""
    return f"{max(a, b):.2f}-{min(a, b):.2f}"


def _ordinal(n):
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _clinch_week(manager, season, roster, spots=PLAYOFF_SPOTS, want=1):
    """The week the manager mathematically clinched a top-`spots` finish
    (a playoff spot, or with spots=BYE_SPOTS a bye), or None if it took
    the final week. Exact (every remaining result, real
    schedule, the site's tiebreakers, a points tiebreaker counted as not
    clinched) once few enough games remain; the schedule-blind bound
    before that."""
    weeks = sorted({_week_sort_key(g["week"]) for g in season})
    for wk in weeks:
        if wk >= REGULAR_SEASON_GAMES:
            return None
        played = [g for g in season if _week_sort_key(g["week"]) <= wk]
        later = [g for g in season if _week_sort_key(g["week"]) > wk]
        st = rank_season_games(played, roster)
        if len(later) <= EXACT_CLINCH_GAMES:
            managers = [r["manager"] for r in st]
            idx = {m: i for i, m in enumerate(managers)}
            games = [(idx[g["away_manager"]], idx[g["home_manager"]]) for g in later]
            statuses, _ = playoff_paths.enumerate_statuses(played, managers, games, spots)
            if all(s == want for s in statuses[idx[manager]]):
                return wk
        elif spots == PLAYOFF_SPOTS and want == 1:
            records = {r["manager"]: (r["wins"], r["losses"]) for r in st}
            played_n = {r["manager"]: r["wins"] + r["losses"] + r["ties"] for r in st}
            if manager in compute_clinched_playoffs(records, played_n):
                return wk
    return None


def _seed_tiebreak(manager, standings, season):
    """How the manager's seed was settled against teams with the same
    record: None if nobody shared it, else the tied teams and whether
    head-to-head or total points decided it."""
    me = next(r for r in standings if r["manager"] == manager)
    tied = [r["manager"] for r in standings
            if (r["wins"], r["losses"], r["ties"]) == (me["wins"], me["losses"], me["ties"])]
    if len(tied) < 2:
        return None
    met = {frozenset(p): [g for g in season if {g["away_manager"], g["home_manager"]} == set(p)]
           for p in combinations(tied, 2)}
    beat = defaultdict(int)
    undecided = len(tied) > 2 and len({len(v) for v in met.values()}) > 1
    for pair, games in met.items():
        a, b = tuple(pair)
        wa = sum(g["winner"] == a for g in games if not g["tie"])
        wb = sum(g["winner"] == b for g in games if not g["tie"])
        if wa > wb:
            beat[a] += 1
        elif wb > wa:
            beat[b] += 1
        else:
            undecided = True
    by = "total points" if undecided or len({beat[m] for m in tied}) < len(tied) else "head-to-head"
    seed_of = {r["manager"]: i + 1 for i, r in enumerate(standings)}
    lo, hi = min(seed_of[m] for m in tied), max(seed_of[m] for m in tied)
    if lo <= BYE_SPOTS < hi:
        stake = (f"the last first-round bye (the {_ordinal(BYE_SPOTS)} seed); "
                 "the team that lost the tiebreaker plays in the quarterfinals")
    elif lo <= PLAYOFF_SPOTS < hi:
        stake = "the last playoff spot; the team that lost the tiebreaker missed the playoffs"
    else:
        stake = "seeding only: every tied team finished in the same playoff tier"
    return {
        "tied_with": [m for m in tied if m != manager],
        "shared_record": f"{me['wins']}-{me['losses']}" + (f"-{me['ties']}" if me["ties"] else ""),
        "decided_by": by,
        "what_it_decided": stake,
        "seeds": {m: seed_of[m] for m in tied},
        "won_the_tiebreaker": seed_of[manager] == lo,
    }


def _ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


# Story labels for "How we got here", in priority order: a team gets the
# first one it fits that no higher-priority team has taken (each label is
# used once a season). Mr. Consistent / Wild Ride are relative (steadiest /
# most up-and-down weekly scoring of the six) and Steady climb fits anyone.
LABEL_ORDER = [
    "By the Skin of Their Teeth", "Late-Season Surge", "Held On for Dear Life",
    "Ran Out of Gas", "Late Bloomer", "Wire to Wire", "Top Dog", "Early Lock",
    "Never a Doubt", "Mr. Consistent", "Wild Ride", "Steady Climb",
]
EARLY_LOCK_WEEK = 11
WIRE_TO_WIRE_FROM = 3


def _label_fits(f):
    """Every absolute label this team's facts fit, in LABEL_ORDER."""
    fits = set()
    if f["seed_tiebreak"] and f["seed"] >= PLAYOFF_SPOTS - 1:
        fits.add("By the Skin of Their Teeth")
    if f["worst_rank_after_week_7"] > PLAYOFF_SPOTS and f["last_4_wins"] >= 3:
        fits.add("Late-Season Surge")
    # Not clinched until the final week only counts from the 4 seed down:
    # a 3 seed that closed 6-1 (Daniel 2026) surged, it didn't scrape in.
    if f["seed"] == PLAYOFF_SPOTS or (f["clinch_week"] is None and f["seed"] >= 4):
        fits.add("By the Skin of Their Teeth")
    # Near the top at Week 10, then slid: "held on" only when the playoff
    # spot itself was in doubt late; a team that had clinched early just
    # ran out of gas (Jay 2025: #1 for 10 weeks, clinched by Week 10, 1-3).
    slid = f["rank_after_week_10"] <= 3 and f["seed"] > f["rank_after_week_10"]
    if slid and f["seed"] >= f["rank_after_week_10"] + 2 and (f["clinch_week"] or 99) >= REGULAR_SEASON_GAMES - 2:
        fits.add("Held On for Dear Life")
    if slid and f["last_4_wins"] <= 1:
        fits.add("Ran Out of Gas")
    w, l = f["first_half_wins"], f["first_half_losses"]
    if l > w:
        fits.add("Late Bloomer")
    if f["at_1_from_week_3"]:
        fits.add("Wire to Wire")
    if f["seed"] == 1:
        fits.add("Top Dog")
    if f["clinch_week"] is not None and f["clinch_week"] <= EARLY_LOCK_WEEK:
        fits.add("Early Lock")
    if f["weeks_in_top_6"] >= REGULAR_SEASON_GAMES - 2:
        fits.add("Never a Doubt")
    fits.add("Steady Climb")
    return fits


def assign_labels(stories):
    """Give each playoff team (story dicts, seed order) a label nobody else
    has, preferring each team's highest-priority fit; ties go to the higher
    seed. Sets story["label"] and story["label_fits"]."""
    from itertools import permutations
    spreads = [st["weekly_score_spread"] for st in stories]
    options = []
    for st in stories:
        fits = _label_fits(st)
        if st["weekly_score_spread"] == min(spreads):
            fits.add("Mr. Consistent")
        if st["weekly_score_spread"] == max(spreads):
            fits.add("Wild Ride")
        options.append([lab for lab in LABEL_ORDER if lab in fits])
    best = None
    pool = [lab for lab in LABEL_ORDER if any(lab in o for o in options)]
    for combo in permutations(pool, len(stories)):
        if all(lab in o for lab, o in zip(combo, options)):
            ranks = tuple(o.index(lab) for lab, o in zip(combo, options))
            key = (sum(ranks), ranks)
            if best is None or key < best[0]:
                best = (key, combo)
    for i, st in enumerate(stories):
        st["label_fits"] = options[i]
        # No unique set possible (very unlikely): fall back to each team's
        # own best fit, even if repeated.
        st["label"] = best[1][i] if best else options[i][0]


def team_story(manager, seed, standings, season, roster, points_rank, luck):
    """Facts for one playoff team's "How we got here" write-up."""
    mine = sorted((g for g in season if manager in (g["away_manager"], g["home_manager"])),
                  key=lambda g: _week_sort_key(g["week"]))
    results = [_side(g, manager)[3] for g in mine]
    margins = [(_side(g, manager)[0] - _side(g, manager)[2], g) for g in mine]
    weeks = sorted({_week_sort_key(g["week"]) for g in season})
    ranks = {}
    for wk in weeks:
        st = rank_season_games([g for g in season if _week_sort_key(g["week"]) <= wk], roster)
        ranks[wk] = next(i + 1 for i, r in enumerate(st) if r["manager"] == manager)
    worst_wk = max(weeks, key=lambda w: (ranks[w], w))
    big_win = max(margins, key=lambda x: x[0])
    bad_loss = min(margins, key=lambda x: x[0])

    def game_line(margin, g):
        own, opp, opp_score, _ = _side(g, manager)
        return {"week": _week_sort_key(g["week"]), "opponent": opp,
                "score": _score(own, opp_score), "margin": round(abs(margin), 2)}

    half = REGULAR_SEASON_GAMES // 2
    facts = {
        "manager": manager,
        "seed": seed,
        "record": _record(results),
        "points_for": round(sum(_side(g, manager)[0] for g in mine), 2),
        "points_rank": points_rank,
        "luck_factor": f"{luck * 100:+.1f}%" if luck is not None else None,
        "first_half_record": _record(results[:half]),
        "first_half_wins": results[:half].count("W"),
        "first_half_losses": results[:half].count("L"),
        "weekly_score_spread": round(statistics.pstdev([_side(g, manager)[0] for g in mine]), 2),
        "second_half_record": _record(results[half:]),
        "last_4_record": _record(results[-4:]),
        "last_4_wins": results[-4:].count("W"),
        "longest_win_streak": _longest(results, "W"),
        "longest_losing_streak": _longest(results, "L"),
        "weeks_in_top_6": sum(1 for w in weeks if ranks[w] <= PLAYOFF_SPOTS),
        "weeks_at_1": sum(1 for w in weeks if ranks[w] == 1),
        # Wire to Wire: #1 every week from Week 3 to the end (Weeks 1-2 are
        # too early to count), which also means the 1 seed.
        "at_1_from_week_3": all(ranks[w] == 1 for w in weeks if w >= WIRE_TO_WIRE_FROM),
        "best_rank": min(ranks.values()),
        "worst_rank": ranks[worst_wk],
        "worst_rank_week": worst_wk,
        "worst_rank_after_week_7": max(ranks[w] for w in weeks if w >= 7),
        "rank_after_week_10": ranks.get(10, ranks[weeks[-1]]),
        "clinch_week": _clinch_week(manager, season, roster),
        "has_bye": seed <= BYE_SPOTS,
        "clinched_bye_week": (_clinch_week(manager, season, roster, BYE_SPOTS)
                              if seed <= BYE_SPOTS else None),
        "seed_tiebreak": _seed_tiebreak(manager, standings, season),
        "biggest_win": game_line(*big_win) if big_win[0] > 0 else None,
        "worst_loss": game_line(*bad_loss) if bad_loss[0] < 0 else None,
    }
    return facts


def miss_story(manager, rank, standings, season, roster, points_rank, against_rank):
    """Facts for one non-playoff team's "See you next year" write-up."""
    mine = sorted((g for g in season if manager in (g["away_manager"], g["home_manager"])),
                  key=lambda g: _week_sort_key(g["week"]))
    results = [_side(g, manager)[3] for g in mine]
    weeks = sorted({_week_sort_key(g["week"]) for g in season})
    ranks = {}
    for wk in weeks:
        st = rank_season_games([g for g in season if _week_sort_key(g["week"]) <= wk], roster)
        ranks[wk] = next(i + 1 for i, r in enumerate(st) if r["manager"] == manager)
    n = len(standings)   # this season's teams (the roster file lists every past manager too)
    row = next(r for r in standings if r["manager"] == manager)

    lows = 0
    for wk in weeks:
        scores = [(g["away_score"], g["away_manager"]) for g in season if _week_sort_key(g["week"]) == wk]
        scores += [(g["home_score"], g["home_manager"]) for g in season if _week_sort_key(g["week"]) == wk]
        bottom = min(sc for sc, _ in scores)
        lows += any(m == manager and sc == bottom for sc, m in scores)
    low_g = min(mine, key=lambda g: _side(g, manager)[0])
    own, opp, opp_score, _ = _side(low_g, manager)
    margins = [(_side(g, manager)[0] - _side(g, manager)[2], g) for g in mine]
    bad = min(margins, key=lambda x: x[0])

    facts = {
        "manager": manager,
        "final_rank": rank,
        "teams_in_league": n,
        "record": _record(results),
        "points_for": round(row["points_for"], 2),
        "points_rank": points_rank,
        "points_against": round(row["points_against"], 2),
        "points_against_rank": against_rank,
        "longest_losing_streak": _longest(results, "L"),
        "lowest_score": {"week": _week_sort_key(low_g["week"]), "points": round(own, 2),
                         "opponent": opp, "opponent_points": round(opp_score, 2)},
        "weeks_with_the_leagues_lowest_score": lows,
        "weeks_in_last_place": sum(1 for w in weeks if ranks[w] == n),
        "best_rank_all_season": min(ranks.values()),
        "eliminated_by_week": _clinch_week(manager, season, roster, PLAYOFF_SPOTS, want=0),
    }
    if bad[0] < 0:
        o_own, o_opp, o_opp_score, _ = _side(bad[1], manager)
        facts["worst_loss"] = {"week": _week_sort_key(bad[1]["week"]), "opponent": o_opp,
                               "score": _score(o_own, o_opp_score)}
    if rank == n:
        facts["last_place"] = True
        facts["clinched_last_place_by_week"] = _clinch_week(manager, season, roster, n - 1, want=0)
    return facts


def _points_race(season):
    """Regular-season points per manager, most first."""
    pf = defaultdict(float)
    for g in season:
        pf[g["away_manager"]] += g["away_score"]
        pf[g["home_manager"]] += g["home_score"]
    return sorted(pf.items(), key=lambda kv: -kv[1])


def points_champion(all_games, year):
    """Facts for the Points Champion section after Week 14: the season's
    regular-season points leader, how they won it, and their points-title
    history (titles, and how close they came in earlier seasons)."""
    season = [g for g in all_games if g["year"] == year and g["game_type"] == "Regular"]
    weeks = sorted({_week_sort_key(g["week"]) for g in season})
    race = _points_race(season)
    champ, total = race[0]
    mine = sorted((g for g in season if champ in (g["away_manager"], g["home_manager"])),
                  key=lambda g: _week_sort_key(g["week"]))
    results = [_side(g, champ)[3] for g in mine]
    best = max(mine, key=lambda g: _side(g, champ)[0])
    b_own, b_opp, b_opp_score, b_res = _side(best, champ)
    highs = 0
    for wk in weeks:
        wk_games = [g for g in season if _week_sort_key(g["week"]) == wk]
        top = max(max(g["away_score"], g["home_score"]) for g in wk_games)
        highs += any(_side(g, champ)[0] == top for g in wk_games
                     if champ in (g["away_manager"], g["home_manager"]))
    margins = [_side(g, champ)[0] - _side(g, champ)[2] for g in mine]
    team_name = mine[-1]["away_team"] if mine[-1]["away_manager"] == champ else mine[-1]["home_team"]

    history = []
    for y in sorted({g["year"] for g in all_games if g["year"] < year}):
        past = [g for g in all_games if g["year"] == y and g["game_type"] == "Regular"]
        prace = _points_race(past)
        managers = [m for m, _ in prace]
        if champ not in managers:
            continue
        rank = managers.index(champ) + 1
        mine_total = dict(prace)[champ]
        entry = {"year": y, "points_rank": rank, "points": round(mine_total, 2)}
        if rank == 1:
            entry["won_the_points_title"] = True
        else:
            entry["points_champion_that_year"] = prace[0][0]
            entry["points_behind_the_champion"] = round(prace[0][1] - mine_total, 2)
        history.append(entry)

    slug = "-".join("".join(c for c in w if c.isalnum()) for w in champ.lower().split())
    return {
        "year": year,
        "manager": champ,
        "team": team_name,
        "card_file": f"points-champion-{year}-{slug}",
        "facts": {
            "manager": champ,
            "season": year,
            "total_points": round(total, 2),
            "points_per_game": round(total / len(mine), 2),
            "record": _record(results),
            "runner_up": race[1][0],
            "margin_over_runner_up": round(total - race[1][1], 2),
            "points_above_league_average": round(total - sum(v for _, v in race) / len(race), 2),
            "biggest_week": {"week": _week_sort_key(best["week"]), "points": round(b_own, 2),
                             "opponent": b_opp, "opponent_points": round(b_opp_score, 2),
                             "result": "won" if b_res == "W" else "lost" if b_res == "L" else "tied"},
            "weeks_with_the_leagues_highest_score": highs,
            "average_scoring_margin": round(sum(margins) / len(margins), 2),
            "previous_points_titles": [h["year"] for h in history if h.get("won_the_points_title")],
            "previous_seasons": history,
        },
    }


def career(manager, year, all_games, roster):
    """Facts for one playoff team's "Who's who" write-up, across every
    season through this one (this season's playoff trip included)."""
    years = sorted({g["year"] for g in all_games if g["game_type"] == "Regular"
                    and manager in (g["away_manager"], g["home_manager"]) and g["year"] <= year})
    playoffs, titles, runner_ups, points_titles, last_places, best = [], [], [], [], [], None
    order = {"Quarterfinal": 1, "Semifinal": 2, "Championship": 3}
    po_results = []
    for y in years:
        reg = [g for g in all_games if g["year"] == y and g["game_type"] == "Regular"]
        po = [g for g in all_games if g["year"] == y and g["game_type"] != "Regular"]
        st = rank_season_games(reg, roster)
        pf = defaultdict(float)
        for g in reg:
            pf[g["away_manager"]] += g["away_score"]
            pf[g["home_manager"]] += g["home_score"]
        if y < year and pf and max(pf, key=pf.get) == manager:
            points_titles.append(y)
        if y < year and st and st[-1]["manager"] == manager:
            last_places.append(y)
        mine = [g for g in po if manager in (g["away_manager"], g["home_manager"])]
        if y == year or mine:
            playoffs.append(y)
        po_results += [_side(g, manager)[3] for g in mine]
        if mine and y < year:
            final = max(mine, key=lambda g: order.get(g["game_type"], 0))
            if final["game_type"] == "Championship":
                (titles if final["winner"] == manager else runner_ups).append(y)
            finish = ("champion" if final["game_type"] == "Championship" and final["winner"] == manager
                      else "runner-up" if final["game_type"] == "Championship"
                      else "lost in the semifinals" if final["game_type"] == "Semifinal"
                      else "lost in the quarterfinals")
            rank = {"champion": 4, "runner-up": 3, "lost in the semifinals": 2, "lost in the quarterfinals": 1}
            if best is None or rank[finish] > rank[best]:
                best = finish
    earlier = [y for y in playoffs if y < year]
    return {
        "manager": manager,
        "seasons_in_league": len(years),
        "playoff_appearance_number": len(playoffs),
        "first_playoff_appearance": not earlier,
        "previous_playoff_years": earlier,
        "seasons_since_last_playoffs": (year - max(earlier)) if earlier else None,
        "career_playoff_record": _record(po_results),
        "championships": titles,
        "runner_ups": runner_ups,
        "points_titles": points_titles + ([year] if _points_leader(all_games, year) == manager else []),
        "last_place_finishes": last_places,
        "best_previous_finish": best or "never made the playoffs before",
    }


def _points_leader(all_games, year):
    pf = defaultdict(float)
    for g in all_games:
        if g["year"] == year and g["game_type"] == "Regular":
            pf[g["away_manager"]] += g["away_score"]
            pf[g["home_manager"]] += g["home_score"]
    return max(pf, key=pf.get) if pf else None


def bye_note(all_games, year):
    """How past bye teams did: a bye team is one that made the playoffs
    without playing a quarterfinal. Nobody named."""
    teams = titles = finals = 0
    seasons = 0
    for y in sorted({g["year"] for g in all_games if g["year"] < year}):
        po = [g for g in all_games if g["year"] == y and g["game_type"] != "Regular"]
        title = [g for g in po if g["game_type"] == "Championship" and not g["tie"]]
        if not title:
            continue
        seasons += 1
        qf = {m for g in po if g["game_type"] == "Quarterfinal" for m in (g["away_manager"], g["home_manager"])}
        sf = {m for g in po if g["game_type"] == "Semifinal" for m in (g["away_manager"], g["home_manager"])}
        byes = sf - qf
        teams += len(byes)
        finals += len(byes & {title[0]["away_manager"], title[0]["home_manager"]})
        titles += title[0]["winner"] in byes
    if not seasons:
        return None
    return {"seasons": seasons, "bye_teams": teams, "reached_final": finals, "won_title": titles,
            "first_year": min(y for y in {g["year"] for g in all_games if g["year"] < year}
                              if any(g["year"] == y and g["game_type"] == "Championship" for g in all_games))}


def _played_weeks(manager, year, all_games):
    """ESPN week numbers of the games this manager actually played this
    season (playoff P1 = Week 15). Lineups are saved for every team every
    week, bye and consolation weeks included, so this is what to count."""
    weeks = set()
    for g in all_games:
        if g["year"] == year and manager in (g["away_manager"], g["home_manager"]):
            w = str(g["week"])
            weeks.add(REGULAR_SEASON_GAMES + int(w[1:]) if w.startswith("P") else int(w))
    return weeks


def _hot_players(manager, year, lineups, all_games, last_games=None):
    """{player, position, points} for the manager's best starter, summed
    over the games they actually played this season, or over their last
    `last_games` games if given."""
    totals = defaultdict(float)
    pos = {}
    played = _played_weeks(manager, year, all_games)
    entries = [e for e in lineups if e["year"] == str(year) and e["manager"] == manager
               and str(e["week"]).isdigit() and int(e["week"]) in played]
    if last_games:
        top = sorted({int(e["week"]) for e in entries})[-last_games:]
        entries = [e for e in entries if int(e["week"]) in top]
    for e in entries:
        for p in e["players"]:
            if p.get("started"):
                totals[p["name"]] += p["points"]
                pos[p["name"]] = p["position"]
    if not totals:
        return None
    name = max(totals, key=totals.get)
    return {"player": name, "position": pos[name], "points": round(totals[name], 2)}


def matchup_facts(a, b, seeds, year, all_games, lineups, strength):
    """Facts for one coming playoff game between managers a and b."""
    season = [g for g in all_games if g["year"] == year]
    reg = [g for g in season if g["game_type"] == "Regular"]

    def side(m):
        mine = sorted((g for g in reg if m in (g["away_manager"], g["home_manager"])),
                      key=lambda g: _week_sort_key(g["week"]))
        scores = [_side(g, m)[0] for g in mine]
        po = [g for g in season if g["game_type"] != "Regular" and m in (g["away_manager"], g["home_manager"])]
        return {
            "manager": m, "seed": seeds.get(m),
            "record": _record([_side(g, m)[3] for g in mine]),
            "points_per_game": round(sum(scores) / len(scores), 2) if scores else None,
            "last_4_average": round(sum(scores[-4:]) / len(scores[-4:]), 2) if scores else None,
            "this_postseason": [{"round": g["game_type"], "opponent": _side(g, m)[1],
                                 "score": _score(_side(g, m)[0], _side(g, m)[2]),
                                 "result": "won" if _side(g, m)[3] == "W" else "lost"} for g in po],
            # Totals, not single games: the AI once called a 3-game total
            # "a 59.80-point output last game".
            "season_top_scorer_total_points_this_season": _hot_players(m, year, lineups, all_games),
            "hottest_player_total_points_over_last_3_games": _hot_players(m, year, lineups, all_games, last_games=3),
        }

    this_season = [{"week": g["week"], "winner": g["winner"],
                    "score": f"{max(g['away_score'], g['home_score']):.2f}-{min(g['away_score'], g['home_score']):.2f}"}
                   for g in season if {g["away_manager"], g["home_manager"]} == {a, b} and not g["tie"]]
    past_playoff = [{"year": g["year"], "round": g["game_type"], "winner": g["winner"]}
                    for g in all_games if g["year"] < year and g["game_type"] != "Regular"
                    and {g["away_manager"], g["home_manager"]} == {a, b} and not g["tie"]]
    sa, sb = strength.get(a, 0.5), strength.get(b, 0.5)
    return {
        "away": side(a), "home": side(b),
        "meetings_this_season": this_season,
        "past_playoff_meetings": past_playoff,
        "win_chance_from_season_scoring": {a: round(100 * playoff_paths.win_chance(sa, sb), 1),
                                           b: round(100 * playoff_paths.win_chance(sb, sa), 1)},
    }


MEETINGS_RANK_TO_MENTION = 20   # top-20 most frequent pairings only


def rivalry(a, b, year, all_games, roster):
    """The head-to-head history behind a coming playoff game, for the
    semifinal and championship previews. Every count is from the game
    log; "angle" is picked by rule, on championship titles only:
      clash_of_titans     - both managers have won a championship
      champion_vs_veteran - only one has
      rags_to_riches      - neither has
    The meeting count and its rank among all pairings are included only
    for a top-20 most frequent pairing.
    """
    pair_counts = defaultdict(int)
    for g in all_games:
        pair_counts[frozenset((g["away_manager"], g["home_manager"]))] += 1
    meetings = pair_counts[frozenset((a, b))]
    rank = 1 + sum(n > meetings for n in pair_counts.values())
    tied = sum(n == meetings for n in pair_counts.values()) > 1

    games = sorted((g for g in all_games if {g["away_manager"], g["home_manager"]} == {a, b}),
                   key=lambda g: (g["year"], _week_sort_key(g["week"])))
    wins = {a: 0, b: 0}
    ties = 0
    for g in games:
        if g["tie"]:
            ties += 1
        else:
            wins[g["winner"]] += 1
    playoff = [{"year": g["year"], "round": g["game_type"], "winner": g["winner"], "loser": g["loser"],
                "score": _score(g["away_score"], g["home_score"])}
               for g in games if g["game_type"] != "Regular" and g["year"] < year and not g["tie"]]
    po_wins = {a: sum(p["winner"] == a for p in playoff), b: sum(p["winner"] == b for p in playoff)}

    people = {}
    for m in (a, b):
        c = career(m, year, all_games, roster)
        people[m] = {
            "championship_titles": c["championships"],
            # Title-game LOSSES only: a title already means a title-game trip.
            "championship_game_losses": c["runner_ups"],
            "points_titles": c["points_titles"],
            "playoff_appearance_number": c["playoff_appearance_number"],
            "career_playoff_record": c["career_playoff_record"],
            "seasons_in_league": c["seasons_in_league"],
        }
    champs = {m: bool(people[m]["championship_titles"]) for m in (a, b)}
    angle = ("clash_of_titans" if champs[a] and champs[b]
             else "rags_to_riches" if not champs[a] and not champs[b]
             else "champion_vs_veteran")

    facts = {
        "all_time_record": {a: wins[a], b: wins[b], **({"ties": ties} if ties else {})},
        "previous_playoff_meetings": playoff,
        "playoff_record_between_them": {a: po_wins[a], b: po_wins[b]},
        "managers": people,
        "combined_championship_titles": sum(len(people[m]["championship_titles"]) for m in (a, b)),
        "combined_championship_game_losses": sum(len(people[m]["championship_game_losses"]) for m in (a, b)),
        "combined_points_titles": sum(len(people[m]["points_titles"]) for m in (a, b)),
        "angle": angle,
    }
    # How often they've met is only worth saying for one of the league's
    # most frequent pairings.
    if rank <= MEETINGS_RANK_TO_MENTION:
        facts.update({
            "all_time_meetings": meetings,
            "meetings_rank_among_all_league_pairings": rank,
            "meetings_rank_is_tied": tied,
            "league_pairings_that_have_met": len(pair_counts),
        })
    if playoff:
        last = playoff[-1]
        facts["rematch_of"] = dict(last, last_season=last["year"] == year - 1)
    return facts


# What the championship preview gets from team_story: the season arc.
TITLE_STORY_KEYS = [
    "points_for", "points_rank", "first_half_record", "second_half_record", "last_4_record",
    "longest_win_streak", "longest_losing_streak", "weeks_in_top_6", "weeks_at_1",
    "best_rank", "worst_rank", "worst_rank_week", "clinch_week", "biggest_win", "worst_loss",
]


def title_stakes(a, b, year, all_games):
    """What a championship would mean for each finalist, worked out here so
    the AI never has to count titles or claim a "first" itself."""
    champs = {g["year"]: g["winner"] for g in all_games
              if g["year"] < year and g["game_type"] == "Championship" and not g["tie"]}
    titles = defaultdict(int)
    for m in champs.values():
        titles[m] += 1
    out = {}
    for m in (a, b):
        n = titles[m] + 1
        out[m] = {
            "championships_with_a_win": n,
            "would_be_first_championship": n == 1,
            "is_the_defending_champion": champs.get(year - 1) == m,
            "would_be_back_to_back_championships": champs.get(year - 1) == m,
            "would_be_the_first_manager_in_league_history_with_this_many_championships":
                n > 1 and n > max(titles.values(), default=0),
        }
    return {"season": year, "past_champions": {str(y): m for y, m in sorted(champs.items())},
            "if_they_win": out}


def _top_starter(manager, year, espn_week, lineups):
    """{player, position, points}: the manager's best starter in one week."""
    for e in lineups:
        if e["year"] == str(year) and e["manager"] == manager and str(e["week"]) == str(espn_week):
            started = [p for p in e["players"] if p.get("started")]
            if started:
                top = max(started, key=lambda p: p["points"])
                return {"player": top["name"], "position": top["position"], "points": top["points"]}
    return None


def add_title_game_facts(mu, seeds, standings, season, all_games, year, roster, points_rank, luck, lineups):
    """Extra facts for the championship preview only (it runs three times
    the length of a semifinal preview): each finalist's season, who carried
    them in each playoff game, the bye, and what a title would mean."""
    for key in ("away", "home"):
        side = mu[key]
        m = side["manager"]
        story = team_story(m, seeds[m], standings, season, roster, points_rank[m], luck.get(m))
        side["season_story"] = {k: story[k] for k in TITLE_STORY_KEYS if story[k] is not None}
        side["had_first_round_bye"] = story["has_bye"]
        for po in side["this_postseason"]:
            espn_week = REGULAR_SEASON_GAMES + {"Quarterfinal": 1, "Semifinal": 2}[po["round"]]
            top = _top_starter(m, year, espn_week, lineups)
            if top:
                po["top_player_in_that_game"] = top
    mu["stakes"] = title_stakes(mu["away"]["manager"], mu["home"]["manager"], year, all_games)


def pairings(phase, seeds, all_games, year, upcoming):
    """The coming round's games as (away, home) manager pairs: ESPN's
    upcoming matchups between playoff teams when present, otherwise the
    fixed bracket."""
    alive = set(seeds)
    season = [g for g in all_games if g["year"] == year and g["game_type"] != "Regular"]
    for g in season:
        if g["loser"] in alive and not g["tie"]:
            alive.discard(g["loser"])
    if upcoming and upcoming.get("year") == year:
        espn = [(m["away_manager"], m["home_manager"]) for m in upcoming.get("matchups", [])
                if m.get("away_manager") in alive and m.get("home_manager") in alive]
        want = {"week14_done": 2, "qf_done": 2, "sf_done": 1}[phase]
        if len(espn) == want:
            return espn
    by_seed = {s: m for m, s in seeds.items()}

    def winner(x, y):
        game = [g for g in season if {g["away_manager"], g["home_manager"]} == {x, y} and not g["tie"]]
        return game[0]["winner"] if game else None
    if phase == "week14_done":
        return [(by_seed[6], by_seed[3]), (by_seed[5], by_seed[4])]
    qf_45, qf_36 = winner(by_seed[4], by_seed[5]), winner(by_seed[3], by_seed[6])
    if phase == "qf_done":
        return [(qf_45, by_seed[1]), (qf_36, by_seed[2])] if qf_45 and qf_36 else []
    sf = [g for g in season if g["game_type"] == "Semifinal" and not g["tie"]]
    return [(sf[0]["winner"], sf[1]["winner"])] if len(sf) == 2 else []


def build(phase, all_games, roster, power, lineups, upcoming):
    """Everything the Post-Season section needs except the narratives."""
    year = max(g["year"] for g in all_games)
    season = [g for g in all_games if g["year"] == year and g["game_type"] == "Regular"]
    standings = rank_season_games(season, roster)
    seeds = {r["manager"]: i + 1 for i, r in enumerate(standings[:PLAYOFF_SPOTS])}
    strength = {r["manager"]: r["breakdown_win_pct"] for r in (power or {}).get("rankings", [])}
    luck = {r["manager"]: r.get("schedule_difficulty") for r in (power or {}).get("rankings", [])}
    pf_order = sorted(standings, key=lambda r: -r["points_for"])
    points_rank = {r["manager"]: i + 1 for i, r in enumerate(pf_order)}

    out = {"phase": phase, "round": ROUND_LABELS[phase], "season": year,
           "seeds": [{"seed": s, "manager": m, "record": next(
               f"{r['wins']}-{r['losses']}" + (f"-{r['ties']}" if r["ties"] else "")
               for r in standings if r["manager"] == m)} for m, s in sorted(seeds.items(), key=lambda kv: kv[1])]}
    if phase == "week14_done":
        out["teams"] = [{"story": team_story(m, s, standings, season, roster, points_rank[m], luck.get(m)),
                         "career": career(m, year, all_games, roster)}
                        for m, s in sorted(seeds.items(), key=lambda kv: kv[1])]
        assign_labels([t["story"] for t in out["teams"]])
        out["bye_note"] = bye_note(all_games, year)
        pa_order = sorted(standings, key=lambda r: -r["points_against"])
        against_rank = {r["manager"]: i + 1 for i, r in enumerate(pa_order)}
        out["missed"] = [{"story": miss_story(r["manager"], i + 1, standings, season, roster,
                                              points_rank[r["manager"]], against_rank[r["manager"]])}
                         for i, r in reversed(list(enumerate(standings))) if i >= PLAYOFF_SPOTS]
    out["matchups"] = [matchup_facts(a, b, seeds, year, all_games, lineups, strength)
                       for a, b in pairings(phase, seeds, all_games, year, upcoming)]
    if phase in ("qf_done", "sf_done"):
        for mu in out["matchups"]:
            mu["rivalry"] = rivalry(mu["away"]["manager"], mu["home"]["manager"], year, all_games, roster)
    if phase == "sf_done":
        for mu in out["matchups"]:
            add_title_game_facts(mu, seeds, standings, season, all_games, year, roster,
                                 points_rank, luck, lineups)
    return out
