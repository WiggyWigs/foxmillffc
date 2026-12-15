"""Draw the back of the Points Champion trading card.

Once a season's regular season is complete, this writes
images/cards/awards/points-champion-<year>-<first>-<last>-back.jpg
from the blank back in assets/ and the season's numbers in
data/stats.json: name, a one-line write-up, points per game, record,
weekly high scores, team name and year.

It never overwrites a back that already exists, so finished cards stay as
they are. The TEST weekly update runs it, and the new back goes live
with the "Promote TestSite to live" workflow like any other image.

Usage: python award_cards.py
"""

import json
import re
from collections import defaultdict
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

SCRIPT_DIR = Path(__file__).resolve().parent
SITE_DIR = SCRIPT_DIR.parent
STATS_PATH = SITE_DIR / "data" / "stats.json"
AWARDS_DIR = SITE_DIR / "images" / "cards" / "awards"
ASSETS_DIR = SITE_DIR / "assets"
BLANK_BACK = ASSETS_DIR / "points-champion-back-blank.jpg"
CINZEL = ASSETS_DIR / "Cinzel-Variable.ttf"
GARAMOND = ASSETS_DIR / "EBGaramond-Variable.ttf"

REGULAR_SEASON_WEEKS = 14

# Layout measured from the 2023-2025 backs (1060 x 1484 px).
CENTER_X = 530
NAVY = (22, 33, 41)
INK = (29, 18, 1)
CREAM = (247, 241, 223)
YEAR_CREAM = (255, 234, 206)


def _font(path, size, weight):
    f = ImageFont.truetype(str(path), size)
    f.set_variation_by_axes([weight])
    return f


def _spaced_width(text, font, spacing):
    return sum(font.getlength(ch) for ch in text) + spacing * (len(text) - 1)


def _draw_spaced(draw, center_x, baseline, text, font, spacing, fill):
    """Text centred on center_x with extra letter spacing, sitting on baseline."""
    x = center_x - _spaced_width(text, font, spacing) / 2
    for ch in text:
        draw.text((x, baseline), ch, font=font, fill=fill, anchor="ls")
        x += font.getlength(ch) + spacing


def _fit(text, size, weight, spacing, max_width, path=CINZEL):
    """Largest font size up to `size` whose text fits in max_width."""
    while size > 10:
        f = _font(path, size, weight)
        if _spaced_width(text, f, spacing) <= max_width:
            return f
        size -= 0.5
    return _font(path, size, weight)


def _wrap(text, font, max_width):
    lines, line = [], ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if font.getlength(trial) <= max_width or not line:
            line = trial
        else:
            lines.append(line)
            line = word
    lines.append(line)
    return lines


_WORDS = {2: "two", 3: "three", 4: "four", 5: "five"}


def _num(x):
    return f"{x:,.2f}"


def season_summary(games, year):
    """The season's points champion and the numbers for the card back,
    or None until all regular-season weeks are in."""
    reg = [g for g in games if g["year"] == year and g["game_type"] == "Regular"]
    weeks = defaultdict(list)
    for g in reg:
        weeks[str(g["week"])].append(g)
    if len(weeks) < REGULAR_SEASON_WEEKS:
        return None

    total = defaultdict(float)
    wins, losses, ties = defaultdict(int), defaultdict(int), defaultdict(int)
    team = {}
    highs = defaultdict(int)
    for wk_games in weeks.values():
        scores = []
        for g in wk_games:
            for side in ("away", "home"):
                m = g[f"{side}_manager"]
                total[m] += g[f"{side}_score"]
                team[m] = g[f"{side}_team"]
                scores.append((g[f"{side}_score"], m))
            if g["tie"]:
                ties[g["away_manager"]] += 1
                ties[g["home_manager"]] += 1
            else:
                wins[g["winner"]] += 1
                losses[g["loser"]] += 1
        top = max(s for s, _ in scores)
        for s, m in scores:
            if s == top:
                highs[m] += 1

    ranked = sorted(total.items(), key=lambda kv: -kv[1])
    champ, points = ranked[0]
    runner_up, second = ranked[1]
    record = f"{wins[champ]}-{losses[champ]}" + (f"-{ties[champ]}" if ties[champ] else "")
    return {
        "year": year,
        "manager": champ,
        "team": team[champ],
        "points": points,
        "runner_up": runner_up,
        "margin": points - second,
        "above_average": points - sum(total.values()) / len(total),
        "ppg": points / len(weeks),
        "record": record,
        "weekly_highs": highs[champ],
    }


def write_up(s, history):
    """The card's write-up: the main sentence, plus a second one when a
    first-time champion had finished runner-up before (Blake Pratt 2026:
    second in 2024 and 2025, and the tightest race yet)."""
    text = _main_sentence(s, history)
    me = s["manager"]
    seconds = [h["year"] for h in history if h["runner_up"] == me]
    first_crown = not any(h["manager"] == me for h in history)
    if seconds and first_crown and "runner-up" not in text and "finishing second" not in text:
        n = _WORDS.get(len(seconds), len(seconds))
        years = " and ".join(str(y) for y in seconds) if len(seconds) <= 2 else \
            ", ".join(str(y) for y in seconds[:-1]) + f" and {seconds[-1]}"
        what = "a runner-up finish" if len(seconds) == 1 else f"{n} runner-up finishes"
        text += f" Finally claimed it in {s['year']} after {what} ({years})."
    return text


def _main_sentence(s, history):
    """One factual sentence for the card. `history` is season_summary()
    for every earlier complete season, oldest first."""
    pts, margin, avg = _num(s["points"]), _num(s["margin"]), _num(s["above_average"])
    me, other = s["manager"], s["runner_up"]
    if not history:
        return (f"Set the bar with {pts} points, finishing {margin} clear of {other} "
                f"and {avg} above the league average.")
    if s["margin"] < min(h["margin"] for h in history):
        return (f"Won the tightest points race yet, edging {other} by {margin} points "
                f"with {pts} in total.")
    if history[-1]["manager"] == me:
        return (f"Defended the scoring crown with {pts} points, finishing {margin} ahead "
                f"of {other} and {avg} above the league average.")
    if any(h["manager"] == me for h in history):
        return (f"Took the scoring crown back with {pts} points, finishing {margin} ahead "
                f"of {other} and {avg} above the league average.")
    streak = 0
    for h in reversed(history):
        if h["runner_up"] != me:
            break
        streak += 1
    if streak:
        after = ("After finishing second last season" if streak == 1 else
                 f"After {_WORDS.get(streak, streak)} straight runner-up finishes")
        return (f"{after}, took the scoring crown with {pts} points, {margin} ahead "
                f"of {other} and {avg} above the league average.")
    return (f"Claimed a first scoring crown with {pts} points, finishing {margin} ahead "
            f"of {other} and {avg} above the league average.")


def draw_back(s, text):
    img = Image.open(BLANK_BACK).convert("RGB")
    d = ImageDraw.Draw(img)

    # Name above the orange rule
    name = s["manager"].upper()
    _draw_spaced(d, CENTER_X, 506, name, _fit(name, 42, 700, 1.85, 700), 1.85, NAVY)

    # Write-up: two centred lines (shrinks if the text runs long)
    size = 27.0
    while True:
        f = _font(GARAMOND, size, 400)
        lines = _wrap(text, f, 780)
        if len(lines) <= 2 or size <= 20:
            break
        size -= 0.5
    pitch = 35 if len(lines) <= 2 else 30
    baseline = 567 if len(lines) <= 2 else 560
    for i, line in enumerate(lines):
        d.text((CENTER_X, baseline + i * pitch), line, font=f, fill=INK, anchor="ms")

    # The three numbers, over their fixed labels
    for cx, value in ((290, f"{s['ppg']:.2f}"), (530, s["record"]), (770, str(s["weekly_highs"]))):
        _draw_spaced(d, cx, 672, value, _fit(value, 36.5, 700, 0, 200), 0, NAVY)

    # Team name in the navy banner
    banner = s["team"].upper()
    _draw_spaced(d, CENTER_X, 833, banner, _fit(banner, 27.5, 700, 3.3, 560), 3.3, CREAM)

    # Year, left of the fixed "• 1 OF 1"
    _draw_spaced(d, 466, 1329, str(s["year"]), _font(CINZEL, 26.5, 700), 1.5, YEAR_CREAM)
    return img


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def main():
    games = json.loads(STATS_PATH.read_text())["games"]
    years = sorted({g["year"] for g in games})
    history = []
    for year in years:
        s = season_summary(games, year)
        if not s:
            print(f"{year}: regular season not complete, no Points Champion back yet.")
            continue
        out = AWARDS_DIR / f"points-champion-{year}-{slug(s['manager'])}-back.jpg"
        if out.exists():
            print(f"{year}: {out.name} already exists, left as is.")
        else:
            text = write_up(s, history)
            draw_back(s, text).save(out, quality=92)
            print(f"{year}: wrote {out.name} ({s['manager']}, {s['team']}): {text}")
            if not (AWARDS_DIR / f"points-champion-{year}-{slug(s['manager'])}-front.jpg").exists():
                print(f"WARNING: no front image for the {year} Points Champion "
                      f"({s['manager']}). Add one and its entry in card-collection.js.")
        history.append(s)


if __name__ == "__main__":
    main()
