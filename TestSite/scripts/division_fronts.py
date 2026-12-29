"""Draw the fronts of the Division Champion insert trading cards.

Every champion's front uses the same banner and the same lettering:

  banner    assets/division-front-<year>.png, a 1060 x 1484 white card with
            only the gold "<year> DIVISION CHAMPION" headline
  art       assets/division-art/<year>-<first>-<last>.png, the person and
            confetti on white, with no text. Art saved at the full card
            size (1060 x 1484) is used exactly as placed, behind the
            banner; anything else is fitted under it
  text      name, team and regular-season record, taken from the game log in
            data/stats.json, never typed by hand
  stamp     assets/serial-<n>-of-<total>.png, bottom right; the order of a
            season's champions in SERIAL_ORDER sets who is 1/2 and 2/2

and writes images/cards/awards/division-champion-<year>-<first>-<last>-front.jpg.
A front is drawn for every art file. All of a season's cards share one text
size, set by the longest name and team, so adding a champion with a longer
name means redrawing that season (--force).

It never overwrites a front that already exists unless run with --force.
The backs are drawn by division_cards.py.

Usage: python division_fronts.py [--force] [--stats path/to/stats.json]
(--stats: for when data/stats.json holds an older season from a TEST run.)
"""

import json
import re
import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont

SCRIPT_DIR = Path(__file__).resolve().parent
SITE_DIR = SCRIPT_DIR.parent
ASSETS_DIR = SITE_DIR / "assets"
ART_DIR = ASSETS_DIR / "division-art"
CARDS_DIR = SITE_DIR / "images" / "cards" / "awards"
STATS_PATH = SITE_DIR / "data" / "stats.json"
FONT = ASSETS_DIR / "Montserrat-SemiBold.ttf"

# Who gets which serial number: first is 1/n. A season not listed gets no stamp.
SERIAL_ORDER = {2025: ["blake-pratt", "greg-wigton"],
                2026: ["blake-pratt", "eddie-mccumiskey"]}
STAMP_WIDTH = 93
STAMP_RIGHT, STAMP_BOTTOM = 1024, 1448   # digits sit level with the record

INK = (8, 8, 8)
ART_TOP, ART_BOTTOM = 178, 1246      # the art fits between these rows
NAME_Y, TEAM_Y, RECORD_Y = 1342, 1395, 1445   # text baselines
NAME_SIZE, SMALL_SIZE = 64, 38       # largest sizes; shrunk to fit
MAX_TEXT_WIDTH = 900
TRACKING = 0.12                      # letter spacing, as a share of the size


def _slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _upper(name):
    """All caps, keeping the small c in names like McCumiskey."""
    return re.sub(r"\bMC(?=[A-Z])", "Mc", name.upper())


def season_facts(games, year):
    """{slug: (name, latest team name, "W-L")} from the regular season."""
    out = {}
    reg = [g for g in games if g["year"] == year and g["game_type"] == "Regular"]
    for g in sorted(reg, key=lambda g: int(g["week"])):
        for side in ("away", "home"):
            m = g[f"{side}_manager"]
            rec = out.setdefault(m, {"team": "", "w": 0, "l": 0, "t": 0})
            rec["team"] = g[f"{side}_team"].strip()
            rec["t" if g["tie"] else "w" if g["winner"] == m else "l"] += 1
    return {_slug(m): (_upper(m), r["team"].upper().replace("'", "\u2019"),
                       f"{r['w']}-{r['l']}" + (f"-{r['t']}" if r["t"] else ""))
            for m, r in out.items()}


def _width(text, size):
    f = ImageFont.truetype(str(FONT), size)
    return sum(f.getlength(c) for c in text) + TRACKING * size * (len(text) - 1)


def _shared_size(texts, size):
    while max(_width(t, size) for t in texts) > MAX_TEXT_WIDTH:
        size -= 1
    return size


def _line(d, cx, y, text, size):
    f = ImageFont.truetype(str(FONT), size)
    x = cx - _width(text, size) / 2
    for c in text:
        d.text((x, y), c, font=f, fill=INK, anchor="ls")
        x += f.getlength(c) + TRACKING * size


def serial_stamp(year, slug):
    order = SERIAL_ORDER.get(year, [])
    if slug not in order:
        return None
    stamp = Image.open(ASSETS_DIR / f"serial-{order.index(slug) + 1}-of-{len(order)}.png").convert("RGBA")
    return stamp.resize((STAMP_WIDTH, round(stamp.height * STAMP_WIDTH / stamp.width)), Image.LANCZOS)


def _lettering_mask(banner):
    """The solid headline: everything the white background can't reach."""
    ink = banner.convert("L").point(lambda v: 0 if v < 120 else 255)
    ImageDraw.floodfill(ink, (0, 0), 128)
    return ink.point(lambda v: 0 if v == 128 else 255)


def draw_front(banner, art, facts, name_size, small_size, stamp=None):
    if art.size == banner.size:
        layer = art
    else:
        scale = min(1, (ART_BOTTOM - ART_TOP) / art.height)
        art = art.resize((round(art.width * scale), round(art.height * scale)), Image.LANCZOS)
        layer = Image.new("RGB", banner.size, "white")
        layer.paste(art, ((banner.width - art.width) // 2, ART_BOTTOM - art.height))
    card = ImageChops.darker(banner, layer)   # white is see-through on both
    card.paste(banner, mask=_lettering_mask(banner))   # the headline covers the art
    d = ImageDraw.Draw(card)
    name, team, record = facts
    _line(d, card.width / 2, NAME_Y, name, name_size)
    _line(d, card.width / 2, TEAM_Y, team, small_size)
    _line(d, card.width / 2, RECORD_Y, record, small_size)
    if stamp:
        card.paste(stamp, (STAMP_RIGHT - stamp.width, STAMP_BOTTOM - stamp.height), stamp)
    return card


def main():
    force = "--force" in sys.argv
    stats_path = Path(sys.argv[sys.argv.index("--stats") + 1]) if "--stats" in sys.argv else STATS_PATH
    games = json.loads(stats_path.read_text())["games"]
    seasons = {}
    for path in sorted(ART_DIR.glob("*.png")):
        year, slug = path.stem.split("-", 1)
        seasons.setdefault(int(year), {})[slug] = path
    for year, arts in seasons.items():
        facts = season_facts(games, year)
        unknown = [s for s in arts if s not in facts]
        if unknown:
            sys.exit(f"ERROR: no {year} regular-season games for {', '.join(unknown)}. Check the art file names.")
        name_size = _shared_size([facts[s][0] for s in arts], NAME_SIZE)
        small_size = _shared_size([facts[s][1] for s in arts], SMALL_SIZE)
        banner = Image.open(ASSETS_DIR / f"division-front-{year}.png").convert("RGB")
        for slug, path in arts.items():
            out = CARDS_DIR / f"division-champion-{year}-{slug}-front.jpg"
            if out.exists() and not force:
                print(f"{out.name} exists; leaving it.")
                continue
            draw_front(banner, Image.open(path).convert("RGB"), facts[slug],
                       name_size, small_size, serial_stamp(year, slug)).save(out, quality=92)
            print(f"Wrote {out.name}: {' / '.join(facts[slug])}")


if __name__ == "__main__":
    main()
