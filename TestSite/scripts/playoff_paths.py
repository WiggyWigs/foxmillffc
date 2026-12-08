"""
Playoff Paths for the Current Season page: for every team still alive,
what it needs from its own remaining games and everyone else's to make
the playoffs (top 6) and, from the publication after Week 12, to finish
1st or 2nd (a bye).

Exact, not simulated: every win/loss combination of the remaining
regular-season games is played out (2^games: 18 games after Week 11 is
262,144) and ranked with the same rules as rank_season_games() in
ingest_csv.py: win %, then a tied group is sorted by pure pairwise
head-to-head among only the tied teams, and if any pair in the group is
undetermined (never played, or split), the head-to-head win counts don't
give a strict order, or (3+ teams) the pairs haven't all met the same
number of times, the whole group goes to total points. Points for games not
yet played are unknown, so a combination where a team's fate rests on a
points tiebreaker counts as "points", neither in nor out.

For each team the combinations are grouped by its own results (which of
its remaining games it wins) and summed up in plain lines:
  - CLINCHED / ELIMINATED / only alive through a total-points tiebreaker
  - needs N of [teams] to finish below W wins: in without any tiebreaker
    if so. The list is every team that can still reach W wins and isn't
    already there; N is how many of them must fall short.
plus a key game: of its own remaining games, the one where a win instead
of a loss adds the most combinations in which it's in without a
tiebreaker (every other game counted as a coin flip); with one week
left, for each line that can end in a tie at the cutoff, the ties
head-to-head settles (and whether it wins them) and, for the ones that
go to total points, the teams it could be tied with and the points gap
to each (outscore the ones ahead, don't get outscored by too much by the
ones behind); and who to cheer
for this week: for each of the coming week's games it isn't playing in,
the winner that leaves it the better chance of making it, with any
total-points tiebreaker settled on the points so far. That chance
weights every combination by how likely it is
(each game's odds from the two teams' breakdown win % so far), so when
two teams it needs to lose play each other, the pick accounts for both
teams' later games and how tough they are.

Called by ingest_csv.py (compute_playoff_paths); writes nothing itself.
"""

from collections import Counter
from itertools import combinations

FIRST_PATHS_WEEK = 11  # playoff paths from the publication after this week
FIRST_BYE_WEEK = 12    # bye paths from the publication after this week
BYE_SPOTS = 2
MAX_GAMES = 20         # at most 2^20 combinations; more and the section is skipped
NEAR_TIE = 0.005       # key games within half a point of share are "just as big"


def first_name(m):
    """Short name for the write-ups; the two Brians keep their last names."""
    return m if m.startswith("Brian") else m.split()[0]


def _plural(n, word):
    return f"{n} {word}" + ("" if n == 1 else "s")


def _join(names, last="&"):
    names = list(names)
    if len(names) <= 2:
        return f" {last} ".join(names)
    return ", ".join(names[:-1]) + f" {last} " + names[-1]


def enumerate_statuses(season_games, managers, games, spots, ties=None, use_h2h=True, h2h_ties=None):
    """statuses[m]: bytearray over every combination (bit i set = the
    first-listed team won game i): 1 in, 0 out, 2 points tiebreaker.
    Returns (statuses, wins so far). If `ties` is a dict, it gets
    ties[c] = (tied group, spots left for it) for every combination that
    goes to total points, and `h2h_ties` (a dict) gets h2h_ties[c] = (tied
    group, spots left, the ones head-to-head puts in) for every tie at the
    cutoff that head-to-head settles. use_h2h=False skips head-to-head and
    sends every tie for the last spots to total points."""
    idx = {m: i for i, m in enumerate(managers)}
    n = len(managers)
    wins = [0] * n
    h2h = [[0] * n for _ in range(n)]
    # Meetings per pair, this season plus the games left (ties count):
    # a 3+-way tie skips head-to-head unless every pair met equally often.
    met = [[0] * n for _ in range(n)]
    for g in season_games:
        a, b = idx[g["away_manager"]], idx[g["home_manager"]]
        met[a][b] += 1
        met[b][a] += 1
    for a, b in games:
        met[a][b] += 1
        met[b][a] += 1
    for g in season_games:
        if g["tie"]:
            continue
        w, l = idx[g["winner"]], idx[g["loser"]]
        wins[w] += 1
        h2h[w][l] += 1
    total = 1 << len(games)
    statuses = [bytearray(total) for _ in range(n)]
    for c in range(total):
        w = wins[:]
        h = [row[:] for row in h2h]
        for i, (a, b) in enumerate(games):
            x, y = (a, b) if (c >> i) & 1 else (b, a)
            w[x] += 1
            h[x][y] += 1
        order = sorted(range(n), key=lambda m: -w[m])
        pos = i = 0
        while i < n and pos < spots:
            j = i
            while j + 1 < n and w[order[j + 1]] == w[order[i]]:
                j += 1
            group = order[i:j + 1]
            size = len(group)
            if pos + size <= spots:
                for m in group:
                    statuses[m][c] = 1
            else:
                undetermined = (not use_h2h
                                or size > 2 and len({met[p][q] for p, q in combinations(group, 2)}) > 1)
                beat = {m: 0 for m in group}
                for p, q in combinations(group, 2):
                    if h[p][q] > h[q][p]:
                        beat[p] += 1
                    elif h[q][p] > h[p][q]:
                        beat[q] += 1
                    else:
                        undetermined = True
                if undetermined or len(set(beat.values())) < size:
                    for m in group:
                        statuses[m][c] = 2
                    if ties is not None:
                        ties[c] = (tuple(sorted(group)), spots - pos)
                else:
                    ranked = sorted(group, key=lambda m: -beat[m])
                    for k, m in enumerate(ranked):
                        statuses[m][c] = 1 if pos + k < spots else 0
                    if h2h_ties is not None:
                        h2h_ties[c] = (tuple(sorted(group)), spots - pos, frozenset(ranked[:spots - pos]))
            pos += size
            i = j + 1
    return statuses, wins


def breakdown_win_pct(season_games, managers):
    """Each manager's share of every other score beaten, week by week
    (ties count half): scoring strength with no schedule luck in it."""
    weeks = {}
    for g in season_games:
        weeks.setdefault(g["week"], []).extend(
            [(g["away_manager"], g["away_score"]), (g["home_manager"], g["home_score"])])
    beat = Counter()
    faced = Counter()
    for scores in weeks.values():
        for m, s in scores:
            for o, t in scores:
                if o != m:
                    faced[m] += 1
                    beat[m] += 1 if s > t else 0.5 if s == t else 0
    return [beat[m] / faced[m] if faced[m] else 0.5 for m in managers]


def win_chance(a, b):
    """Chance a beats b from their breakdown win % (log5), kept in 5-95%."""
    denom = a + b - 2 * a * b
    p = (a - a * b) / denom if denom else 0.5
    return min(0.95, max(0.05, p))


def combo_weights(probs):
    """Chance of every combination (bit i set = the first-listed team won
    game i), from each game's chance for its first-listed team."""
    weights = [1.0]
    for p in probs:
        weights = [w * (1 - p) for w in weights] + [w * p for w in weights]
    return weights


def cheering(m, managers, st, games, game_weeks, probs, weights, points, ties):
    """[{for, against, swing}] for this coming week's games team m isn't
    in: the winner that leaves m the better chance of making it, biggest
    swing first. Games within NEAR_TIE are left out. A total-points
    tiebreaker counts as settled on the points so far (m is in if it's
    among the top `spots left` of the tied group by points), not as a
    miss: a 40-point lead over a team it might tie is real information,
    and counting every tiebreaker as a miss cheered for the wrong side."""
    week = min(game_weeks)

    def made_it(c):
        if st[c] != 2:
            return st[c] == 1
        group, seats = ties[c]
        return sorted(group, key=lambda t: -points[t]).index(m) < seats

    made = [weights[c] if made_it(c) else 0.0 for c in range(len(weights))]
    out = []
    for i, (a, b) in enumerate(games):
        if game_weeks[i] != week or m in (a, b):
            continue
        a_in = sum(w for c, w in enumerate(made) if (c >> i) & 1) / probs[i]
        b_in = sum(w for c, w in enumerate(made) if not (c >> i) & 1) / (1 - probs[i])
        if abs(a_in - b_in) < NEAR_TIE:
            continue
        win, lose = (a, b) if a_in > b_in else (b, a)
        out.append({"for": first_name(managers[win]), "against": first_name(managers[lose]),
                    "swing": round(abs(a_in - b_in), 4)})
    out.sort(key=lambda x: -x["swing"])
    return out


def easiest_and_hardest(m, managers, st, games, probs, weights, points, ties, h2h_ties):
    """Last week only, the short version of a team's chances:
      easiest: the fewest results that guarantee it a spot (its own
               result plus other games; a tie head-to-head settles in its
               favor counts), the likeliest such set when several are as
               short.
      hardest: the likeliest way it gets in only through a tiebreaker: its
               own result, who it ends up tied with, and how the tie is
               settled (head-to-head, or total points with the gaps).
      if_lose: what a loss in its own game(s) leaves: still in, in if
               certain other results go its way (the fewest), only a
               tiebreaker (the likeliest one), or out.
    easiest / hardest are None when there's no such path."""
    n_games = len(games)
    own = [i for i, (a, b) in enumerate(games) if m in (a, b)]
    others = [i for i in range(n_games) if i not in own]
    name = lambda t: first_name(managers[t])

    def own_text(c):
        parts = []
        for i in own:
            a, b = games[i]
            opp = b if a == m else a
            won = ((c >> i) & 1) == (1 if a == m else 0)
            parts.append(("Beat " if won else "Lose to ") + name(opp))
        return " & ".join(parts)

    def result_text(i, first_wins):
        a, b = games[i]
        w, l = (a, b) if first_wins else (b, a)
        return f"{name(l)} loses to {name(w)}"

    def own_base(own_bits):
        base, p_own = 0, 1.0
        for k, i in enumerate(own):
            if (own_bits >> k) & 1:
                base |= 1 << i
                p_own *= probs[i]
            else:
                p_own *= 1 - probs[i]
        return base, p_own

    def fewest(own_options):
        """For the given own results (bit patterns over its own games), the
        smallest set of other results that guarantees it a spot, the
        likeliest when several are as short: (combo, conditions) or None."""
        best = None
        for own_bits in own_options:
            base, p_own = own_base(own_bits)
            for size in range(len(others) + 1):
                if best and size > best[0]:
                    break
                for fixed in combinations(others, size):
                    free = [i for i in others if i not in fixed]
                    for vals in range(1 << size):
                        combo_fixed, p = base, p_own
                        for k, i in enumerate(fixed):
                            if (vals >> k) & 1:
                                combo_fixed |= 1 << i
                                p *= probs[i]
                            else:
                                p *= 1 - probs[i]
                        ok = True
                        for f in range(1 << len(free)):
                            c = combo_fixed
                            for k, i in enumerate(free):
                                if (f >> k) & 1:
                                    c |= 1 << i
                            if st[c] != 1:
                                ok = False
                                break
                        if ok and (best is None or size < best[0] or (size == best[0] and p > best[1])):
                            best = (size, p, combo_fixed, [(i, (vals >> k) & 1) for k, i in enumerate(fixed)])
        return (best[2], best[3]) if best else None

    def likeliest_tie(keep):
        """The likeliest tie at the cutoff it gets in through only by a
        tiebreaker, among combinations where keep(c): (own result text,
        tied group, spots, "h2h" or "points") or None."""
        found = {}
        for c in range(1 << n_games):
            if not keep(c):
                continue
            if h2h_ties and c in h2h_ties and m in h2h_ties[c][0] and m in h2h_ties[c][2]:
                grp, seats, _ = h2h_ties[c]
                key = (own_text(c), grp, seats, "h2h")
            elif st[c] == 2 and ties and c in ties:
                grp, seats = ties[c]
                key = (own_text(c), grp, seats, "points")
            else:
                continue
            found[key] = found.get(key, 0.0) + weights[c]
        return max(found.items(), key=lambda kv: kv[1])[0] if found else None

    def tie_text(tie):
        own_t, grp, seats, kind = tie
        rivals = [t for t in grp if t != m]
        tied = _join([name(t) for t in rivals])
        spot = "" if seats == 1 else f" for {seats} spots"
        if kind == "h2h":
            how = "head-to-head, and you win it."
        else:
            ahead = sorted((t for t in rivals if points[t] > points[m]), key=lambda t: points[t])
            behind = sorted((t for t in rivals if points[t] <= points[m]), key=lambda t: -points[t])
            if seats == 1:
                # Must finish ahead of every one of them.
                bits = ([f"outscore {_join([f'{name(t)} by more than {points[t] - points[m]:.2f}' for t in ahead])}"]
                        if ahead else []) + \
                       ([f"don't get outscored by {_join([f'{name(t)} by more than {points[m] - points[t]:.2f}' for t in behind])}"]
                        if behind else [])
                how = "total points: " + "; ".join(bits) + "."
            else:
                # Only has to finish ahead of len(rivals) - (seats - 1) of them.
                beat = len(rivals) - (seats - 1)
                gaps = ([f"you lead {_join([f'{name(t)} by {points[m] - points[t]:.2f}' for t in behind])}"]
                        if behind else []) + \
                       ([f"you trail {_join([f'{name(t)} by {points[t] - points[m]:.2f}' for t in ahead])}"]
                        if ahead else [])
                how = (f"total points, and you need to finish ahead of {beat} of the {len(rivals)}. "
                       f"Going in, " + "; ".join(gaps) + ".")
        return f"tied with {tied}{spot}. Tiebreaker: {how}"

    def conds_text(conds):
        return " and ".join(result_text(i, v) for i, v in conds)

    # Easiest: any own result.
    easiest = None
    path = fewest(range(1 << len(own)))
    if path:
        c, conds = path
        easiest = own_text(c) + (" and " + conds_text(conds) + "." if conds else ". Nothing else needed.")

    # Hardest: likeliest way in only through a tiebreaker, any own result.
    tie = likeliest_tie(lambda c: True)
    hardest = f"{tie[0]} and end up {tie_text(tie)}" if tie else None

    # If you lose: every own game lost (own bits all set to the opponent).
    lose_bits = sum(1 << k for k, i in enumerate(own) if games[i][0] != m)
    lose_base, _ = own_base(lose_bits)
    lost = lambda c: all(((c >> i) & 1) == ((lose_base >> i) & 1) for i in own)
    lose_states = {st[c] for c in range(1 << n_games) if lost(c)}
    if lose_states == {1}:
        if_lose = "Still in. Nothing else needed."
    elif lose_states == {0}:
        if_lose = "You're out."
    else:
        path = fewest([lose_bits])
        tie = likeliest_tie(lost)
        if path:
            if_lose = "You're in if " + conds_text(path[1]) + "."
            if tie:
                if_lose += (" Otherwise it comes down to a tiebreaker"
                            + (", or you're out." if 0 in lose_states else "."))
            elif 0 in lose_states:
                if_lose += " Otherwise you're out."
        elif tie:
            if_lose = "Only a tiebreaker can get you in: likeliest is ending up " + tie_text(tie)
        else:
            if_lose = "You're out."
    return easiest, hardest, if_lose


def describe(group, own):
    """Plain words for a set of own-result patterns (frozensets of the
    names of opponents beaten): "Win out", "Any 2 wins", "Beat X",
    "Beat X + 1 more win", "1 win, over X or Y", ... joined by "; or "."""
    k = len(own)
    allp = {frozenset(s) for c in range(k + 1) for s in combinations(own, c)}
    if set(group) == allp:
        return "Any result"  # every own result ends the same way
    cands = []
    for c in range(k + 1):
        exact = {p for p in allp if len(p) == c}
        if c == k:
            cands.append(("Win out" if k > 1 else f"Beat {own[0]}", exact))
        elif c == 0:
            cands.append(("Lose out" if k > 1 else f"Lose to {own[0]}", exact))
        else:
            cands.append((_plural(c, "win"), exact))
            cands.append((f"Any {_plural(c, 'win')}" if c > 1 else "Any win",
                          {p for p in allp if len(p) >= c}))
            cands.append((f"{_plural(c, 'win')} or fewer", {p for p in allp if len(p) <= c}))
    for o in own:
        cands.append((f"Beat {o}", {p for p in allp if o in p}))
        for c in range(2, k):
            cands.append((f"Beat {o} + {_plural(c - 1, 'more win')}",
                          {p for p in allp if o in p and len(p) == c}))
    for r in range(2, k):
        for opps in combinations(own, r):
            cands.append((f"1 win, over {_join(opps, 'or')}", {frozenset([o]) for o in opps}))
    for p in allp:
        if 0 < len(p) < k:
            beat = [o for o in own if o in p]
            lost = [o for o in own if o not in p]
            text = (f"1 win, over {beat[0]}" if len(beat) == 1
                    else f"Beat {_join(beat)}, lose to {_join(lost)}")
            cands.append((text, {p}))
    group = set(group)
    cands = [(t, s) for t, s in cands if s <= group]
    chosen, left = [], set(group)
    while left:
        t, s = max(cands, key=lambda ts: (len(ts[1] & left), len(ts[1]), -len(ts[0])))
        chosen.append((t, s))
        left -= s
    # Most wins first ("Win out, or beat X + 1 more win"), later pieces
    # lower-cased so they read as one sentence.
    chosen.sort(key=lambda ts: (-max(len(p) for p in ts[1]), -len(ts[1])))
    texts = [t for t, _ in chosen]
    return ", or ".join([texts[0]] + [t[0].lower() + t[1:] for t in texts[1:]])


def team_paths(m, managers, statuses, wins, losses, games, game_weeks, spots,
               probs=None, weights=None, points=None, ties=None, drawn=None, last_week=False,
               h2h_ties=None):
    """Write-up for one team (index m), or None if every combination has
    it out."""
    st = statuses[m]
    if not any(st):
        return None
    total = len(st)
    own = [i for i, (a, b) in enumerate(games) if m in (a, b)]
    opp = [games[i][1] if games[i][0] == m else games[i][0] for i in own]
    names = [first_name(managers[o]) for o in opp]
    left = Counter()
    for a, b in games:
        left[a] += 1
        left[b] += 1
    final_games = wins[m] + losses[m] + len(own)

    def won(c, j):
        i = own[j]
        return ((c >> i) & 1) == (1 if games[i][0] == m else 0)

    by_pattern = {}
    for c in range(total):
        p = frozenset(names[j] for j in range(len(own)) if won(c, j))
        by_pattern.setdefault(p, []).append(c)

    keyed = {}
    for p, cs in by_pattern.items():
        counts = Counter(st[c] for c in cs)
        W = wins[m] + len(p)
        if counts[1] == len(cs):
            key = ("clinch",)
        elif counts[0] == len(cs):
            key = ("elim",)
        elif counts[1] == 0:
            key = ("points",)  # only a total-points tiebreaker can get it in
        else:
            beaten = {opp[j] for j in range(len(own)) if names[j] in p}
            already = [o for o in range(len(managers)) if o != m and wins[o] >= W]
            can = [o for o in range(len(managers))
                   if o != m and wins[o] < W and wins[o] + left[o] - (o in beaten) >= W]
            can.sort(key=lambda o: (W - wins[o], o))
            need = max(0, len(can) - (spots - 1 - len(already)))
            if need > len(can):
                # No way in without a tiebreaker: every "in" here comes from
                # head-to-head.
                key = ("tiebreak",)
            else:
                key = ("need", W, need, tuple(first_name(managers[o]) for o in can), counts[0] > 0)
        keyed.setdefault(key, []).append(p)

    def tiebreak(group):
        """Last week only, for these own results: ties at the cutoff that
        head-to-head settles (who it's tied with and whether it wins), and
        every team it can end up tied with in a total-points tiebreaker,
        split into teams ahead of it on points (outscore them this week by
        more than the gap) and behind it (don't let them outscore it by
        more than the gap). None if no tie is possible."""
        if not last_week:
            return None
        rivals = set()
        settled = {}
        for p in group:
            for c in by_pattern[p]:
                if st[c] == 2 and ties and c in ties:
                    rivals.update(t for t in ties[c][0] if t != m)
                elif h2h_ties and c in h2h_ties and m in h2h_ties[c][0]:
                    grp, seats, winners = h2h_ties[c]
                    others = tuple(t for t in grp if t != m)
                    settled[(others, seats)] = m in winners
        if not rivals and not settled:
            return None
        gap = {t: round(points[m] - points[t], 2) for t in rivals}
        return {
            "head_to_head": [
                {"tied_with": [first_name(managers[t]) for t in others], "spots": seats, "wins": won_it}
                for (others, seats), won_it in sorted(settled.items(), key=lambda kv: (not kv[1], len(kv[0][0])))],
            "outscore": [{"manager": first_name(managers[t]), "by": -gap[t]}
                         for t in sorted(rivals, key=lambda t: gap[t]) if gap[t] < 0],
            "hold_off": [{"manager": first_name(managers[t]), "by": gap[t]}
                         for t in sorted(rivals, key=lambda t: gap[t]) if gap[t] >= 0],
        }

    rank = {"clinch": 0, "need": 1, "tiebreak": 2, "points": 2, "elim": 3}
    lines = []
    for key, group in keyed.items():
        when = describe(group, names)
        Ws = {wins[m] + len(p) for p in group}
        if len(Ws) == 1:
            W = Ws.pop()
            when += f" ({W}-{final_games - W})"
        kind = key[0]
        if kind == "clinch":
            text = "CLINCHED."
        elif kind == "elim":
            text = "ELIMINATED."
        elif kind == "points":
            text = "only alive through a total-points tiebreaker."
        elif kind == "tiebreak":
            text = "only gets in through a tiebreaker."
        else:
            _, W, need, lst, can_be_out = key
            tail = " Otherwise it comes down to a tiebreaker" + (" (or they're out)." if can_be_out else ".")
            text = ("in." if need == 0 else
                    f"needs {need} of {', '.join(lst)} to finish below {W} wins.") + tail
        lines.append((rank[kind], -max(len(p) for p in group), when, text, kind,
                      tiebreak(group) if kind in ("need", "points", "tiebreak") else None))
    lines.sort(key=lambda x: x[:4])

    half = total // 2
    swings = []
    for j in range(len(own)):
        w_in = sum(1 for c in range(total) if st[c] == 1 and won(c, j))
        l_in = sum(1 for c in range(total) if st[c] == 1 and not won(c, j))
        swings.append((round((w_in - l_in) / half, 6), -j, w_in / half, l_in / half))
    swings.sort(reverse=True)
    key_game = None
    if swings and swings[0][0] > 0:
        sw, nj, w_pct, l_pct = swings[0]
        j = -nj
        key_game = {
            "week": game_weeks[own[j]], "opponent": names[j],
            "win_in": round(w_pct, 4), "lose_in": round(l_pct, 4),
            "also": [f"Wk {game_weeks[own[-x[1]]]} vs {names[-x[1]]}"
                     for x in swings[1:] if sw - x[0] <= NEAR_TIE],
        }

    counts = Counter(st)
    status = ("clinched" if counts[1] == total else
              "points_only" if counts[1] == 0 else "alive")
    return {
        "manager": managers[m],
        "rank": m + 1,
        "record": f"{wins[m]}-{losses[m]}",
        "remaining": [{"week": game_weeks[own[j]], "opponent": names[j]} for j in range(len(own))],
        "status": status,
        "in_share": round(counts[1] / total, 4),
        "lines": [{"when": w, "text": t, "kind": k, "tiebreak": tb} for _, _, w, t, k, tb in lines],
        "key_game": key_game,
        "summary": (dict(zip(("easiest", "hardest", "if_lose"),
                             easiest_and_hardest(m, managers, st, games, probs, weights, points, ties, h2h_ties)))
                    if last_week and status != "clinched" else None),
        "cheering": (cheering(m, managers, st, games, game_weeks, probs, weights, points, ties)
                     if weights and status != "clinched" else []),
    }


def build(season_games, standings, remaining, remaining_weeks, spots):
    """[write-up] for every team still alive for the top `spots`, in
    standings order (standings: rows from rank_season_games). remaining:
    list of weeks, each a list of (manager, manager) pairs; remaining_weeks:
    the week numbers of those weeks. None if too many games are left."""
    managers = [row["manager"] for row in standings]
    idx = {m: i for i, m in enumerate(managers)}
    games, game_weeks = [], []
    for wk, week in zip(remaining_weeks, remaining):
        for a, b in week:
            games.append((idx[a], idx[b]))
            game_weeks.append(wk)
    if not games or len(games) > MAX_GAMES:
        return None
    # Every total-points tiebreaker, for Cheering (settled on points so
    # far) and, with one week left, spelled out on the page.
    ties = {}
    last_week = len(set(game_weeks)) == 1
    h2h_ties = {}
    statuses, wins = enumerate_statuses(season_games, managers, games, spots, ties, h2h_ties=h2h_ties)
    losses = [row["losses"] for row in standings]
    points = [0.0] * len(managers)
    drawn = [row.get("ties", 0) for row in standings]
    for g in season_games:
        points[idx[g["away_manager"]]] += g["away_score"]
        points[idx[g["home_manager"]]] += g["home_score"]
    strength = breakdown_win_pct(season_games, managers)
    probs = [win_chance(strength[a], strength[b]) for a, b in games]
    weights = combo_weights(probs)
    out = []
    for m in range(len(managers)):
        tp = team_paths(m, managers, statuses, wins, losses, games, game_weeks, spots,
                        probs, weights, points, ties, drawn, last_week, h2h_ties)
        if tp:
            out.append(tp)
    return out
