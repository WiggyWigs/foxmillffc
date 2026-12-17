"""Draw the backs of the playoff insert trading cards.

For every playoff seed of the current season that has a write-up in
playoff_writeups.json, this writes
images/cards/awards/playoffs-<year>-<first>-<last>-back.jpg (the front,
-front.jpg, is supplied artwork) from the blank back in assets/ and the numbers in
data/stats.json:

  header      manager name, team name underneath
  medallion   "#<seed> SEED"
  panel       the write-up, a divider, then the manager's quote
              (550 characters at most together). Each entry in
              playoff_writeups.json is {"writeup", "quote", "quote_by",
              "team"}; quote_by defaults to the manager, team to the
              league's team name, and the quote is optional
  stat boxes  Reg. Season record, Points For (with league rank), Playoff
              Appearances (this season included, with the share of seasons)
              and Playoff Record before this season (byes don't count)
  footer      "'<yy> PLAYOFFS · FOX MILL FFC"

It never overwrites a back that already exists; delete one to redraw it.

Usage: python playoff_cards.py
"""

import json
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

SCRIPT_DIR = Path(__file__).resolve().parent
SITE_DIR = SCRIPT_DIR.parent
STATS_PATH = SITE_DIR / "data" / "stats.json"
WRITEUPS_PATH = SCRIPT_DIR / "playoff_writeups.json"
CARDS_DIR = SITE_DIR / "images" / "cards" / "awards"
ASSETS_DIR = SITE_DIR / "assets"
BLANK_BACK = ASSETS_DIR / "playoff-back-blank.jpg"
BIG_SHOULDERS = ASSETS_DIR / "BigShouldersDisplay-Variable.ttf"
BARLOW_MEDIUM = ASSETS_DIR / "BarlowSemiCondensed-Medium.ttf"
BARLOW_SEMIBOLD = ASSETS_DIR / "BarlowSemiCondensed-SemiBold.ttf"

PLAYOFF_GAME_TYPES = {"Quarterfinal", "Semifinal", "Championship"}
MAX_WRITEUP_CHARS = 550

NAVY = (17, 43, 71)
YELLOW = (249, 215, 46)
ORANGE = (246, 100, 31)
CREAM = (255, 246, 228)

# Zones measured on the 1060 x 1484 blank back: (left, top, right, bottom).
HEADER = (70, 52, 760, 210)
MEDALLION_CENTER = (916, 146)
MEDALLION_TEXT_WIDTH = 150
PANEL = (75, 262, 987, 800)
RIBBON = (47, 842, 565, 923)
BAND = (952, 1004)
STAT_BOXES = (1012, 1271)
COLUMNS = [(45, 287), (294, 526), (532, 775), (782, 1017)]
FOOTER = (175, 1298, 1000, 1422)

LABELS = ["REG. SEASON", "POINTS FOR", "PLAYOFF APPEARANCES", "PLAYOFF RECORD"]


def _shoulders(size, weight):
    f = ImageFont.truetype(str(BIG_SHOULDERS), size)
    f.set_variation_by_axes([weight])
    return f


def _fit(draw, text, max_w, max_h, start, weight):
    """Largest Big Shoulders size (down from start) that fits the box."""
    size = start
    while size > 10:
        f = _shoulders(size, weight)
        l, t, r, b = draw.textbbox((0, 0), text, font=f)
        if r - l <= max_w and b - t <= max_h:
            return f
        size -= 2
    return _shoulders(size, weight)


def _center(draw, cx, cy, text, font, fill):
    draw.text((cx, cy), text, font=font, fill=fill, anchor="mm")


def _caps(name):
    """Upper-case a name for the header, keeping the small c in a Mc name
    (McCumiskey -> McCUMISKEY), as the fronts print it."""
    return " ".join("Mc" + w[2:].upper() if w.startswith("Mc") and len(w) > 2 else w.upper()
                    for w in name.split())


def _ordinal(n):
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _record(w, l, t=0):
    return f"{w}-{l}" + (f"-{t}" if t else "")


def _wrap(draw, text, font, width):
    lines, line = [], ""
    # Split on plain spaces only, so a non-breaking space (Round\u00a01)
    # keeps its words on one line.
    for word in text.split(" "):
        trial = f"{line} {word}".strip()
        if draw.textlength(trial, font=font) <= width:
            line = trial
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


def card_numbers(stats, manager, year):
    standings = stats["current_standings"]["standings"]
    row = next(r for r in standings if r["manager"] == manager)
    by_points = sorted(standings, key=lambda r: r["points_for"], reverse=True)
    points_rank = by_points.index(row) + 1

    seasons = stats["managers"][manager]["seasons"]
    # Playoff appearances count this season: every card is for a playoff
    # seed, and made_playoffs isn't set until the season is over.
    played = [y for y in seasons if int(y) <= year]
    made = [y for y in played if int(y) == year or seasons[y].get("made_playoffs")]
    rate = round(100 * len(made) / len(played))

    w = l = t = 0
    for g in stats["games"]:
        if g.get("game_type") not in PLAYOFF_GAME_TYPES or int(g["year"]) >= year:
            continue
        if manager not in (g["home_manager"], g["away_manager"]):
            continue
        if g.get("tie"):
            t += 1
        elif g["winner"] == manager:
            w += 1
        else:
            l += 1

    return [
        (_record(row["wins"], row["losses"], row.get("ties", 0)), ""),
        (f"{row['points_for']:,.0f}", f"{_ordinal(points_rank)} in league"),
        (str(len(made)), f"{rate}% playoff rate"),
        (_record(w, l, t), f"before {year}"),
    ]


def draw_back(out_path, manager, team, seed, year, writeup, quote, quote_by, numbers):
    img = Image.open(BLANK_BACK).convert("RGB")
    d = ImageDraw.Draw(img)

    # Header: name over team name.
    hl, ht, hr, hb = HEADER
    hw, hh = hr - hl, hb - ht
    name_f = _fit(d, _caps(manager), hw, hh * 0.58, 110, 900)
    team_f = _fit(d, team.upper(), hw, hh * 0.30, 52, 700)
    cx = (hl + hr) / 2
    _center(d, cx, ht + hh * 0.36, _caps(manager), name_f, CREAM)
    _center(d, cx, ht + hh * 0.82, team.upper(), team_f, YELLOW)

    # Medallion.
    mx, my = MEDALLION_CENTER
    num_f = _fit(d, f"#{seed}", MEDALLION_TEXT_WIDTH, 90, 96, 900)
    seed_f = _fit(d, "SEED", MEDALLION_TEXT_WIDTH * 0.8, 44, 44, 800)
    _center(d, mx, my - 18, f"#{seed}", num_f, NAVY)
    _center(d, mx, my + 42, "SEED", seed_f, NAVY)

    # Write-up, then a divider, then the quote (centred, bolder) and who
    # said it. Largest size (from 38px down) where it all fits the panel.
    pl, pt, pr, pb = PANEL
    pw = pr - pl
    for size in range(38, 22, -1):
        body = ImageFont.truetype(str(BARLOW_MEDIUM), size)
        bold = ImageFont.truetype(str(BARLOW_SEMIBOLD), size + 2)
        by_f = _shoulders(size, 800)
        line_h = round(size * 1.32)
        lines = _wrap(d, writeup, body, pw)
        # Keep the quote's last two words together so it never ends on
        # a lone word.
        q_text = quote
        if " " in q_text:
            head, tail = q_text.rsplit(" ", 1)
            q_text = f"{head}\u00a0{tail}"
        q_lines = _wrap(d, f"\u201c{q_text}\u201d", bold, pw - 60) if quote else []
        gap = round(line_h * 0.9)
        total = line_h * len(lines)
        if quote:
            total += 2 * gap + round(line_h * 1.08) * len(q_lines) + line_h
        if total <= pb - pt:
            break
    y = pt + ((pb - pt) - total) / 2
    for line in lines:
        d.text((pl, y), line, font=body, fill=NAVY)
        y += line_h
    if quote:
        # Divider: two short orange rules either side of a diamond.
        cy, cx = y + gap / 2 + line_h * 0.15, (pl + pr) / 2
        r = 9
        d.line([(cx - 190, cy), (cx - r - 14, cy)], fill=ORANGE, width=4)
        d.line([(cx + r + 14, cy), (cx + 190, cy)], fill=ORANGE, width=4)
        d.polygon([(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)], fill=ORANGE)
        y += gap
        for line in q_lines:
            d.text((cx, y), line, font=bold, fill=NAVY, anchor="ma")
            y += round(line_h * 1.08)
        d.text((cx, y + line_h * 0.2), f"\u2014 {_caps(quote_by)}", font=by_f, fill=ORANGE, anchor="ma")

    # Ribbon.
    rl, rt, rr, rb = RIBBON
    rib_f = _fit(d, "THE NUMBERS", (rr - rl) * 0.8, (rb - rt) * 0.62, 64, 900)
    _center(d, (rl + rr) / 2, (rt + rb) / 2, "THE NUMBERS", rib_f, CREAM)

    # Band labels and stat boxes.
    bt, bb = BAND
    st, sb = STAT_BOXES
    # One size for all four labels: the largest the longest one allows.
    lab_size = min(_fit(d, label, cr - cl - 12, (bb - bt) * 0.62, 36, 800).size
                   for (cl, cr), label in zip(COLUMNS, LABELS))
    lab_f = _shoulders(lab_size, 800)
    for (cl, cr), label, (value, caption) in zip(COLUMNS, LABELS, numbers):
        ccx, cw = (cl + cr) / 2, cr - cl - 24
        _center(d, ccx, (bt + bb) / 2, label, lab_f, NAVY)
        val_f = _fit(d, value, cw - 30, (sb - st) * 0.55, 150, 900)
        # With no caption the number sits in the middle of its box.
        val_y = st + (sb - st) * (0.42 if caption else 0.5)
        _center(d, ccx, val_y, value, val_f, NAVY)
        if caption:
            cap_f = _fit(d, caption, cw, 40, 36, 700)
            _center(d, ccx, st + (sb - st) * 0.84, caption.upper(), cap_f, NAVY)

    # Footer.
    fl, ft, fr, fb = FOOTER
    foot = f"'{str(year)[-2:]} PLAYOFFS · FOX MILL FFC"
    foot_f = _fit(d, foot, fr - fl, (fb - ft) * 0.5, 64, 800)
    _center(d, (fl + fr) / 2, (ft + fb) / 2, foot, foot_f, CREAM)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, quality=92)


def _slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def main():
    stats = json.loads(STATS_PATH.read_text())
    post = stats.get("postseason") or {}
    year = post.get("season")
    seeds = post.get("seeds") or []
    if not year or not seeds:
        print("No playoff seeds yet; nothing to draw.")
        return

    writeups = json.loads(WRITEUPS_PATH.read_text()).get(str(year), {})
    teams = {r["manager"]: r["team_name"] for r in stats["current_standings"]["standings"]}

    for s in seeds:
        manager = s["manager"]
        base = CARDS_DIR / f"playoffs-{year}-{_slug(manager)}"
        front, back = base.with_name(base.name + "-front.jpg"), base.with_name(base.name + "-back.jpg")
        entry = writeups.get(manager) or {}
        if isinstance(entry, str):
            entry = {"writeup": entry}
        writeup = entry.get("writeup", "")
        quote = entry.get("quote", "")
        quote_by = entry.get("quote_by", manager)
        # "team" overrides the league's team name, to match the front.
        team = entry.get("team", teams[manager])
        if back.exists():
            print(f"{back.name} exists; leaving it.")
            continue
        if not writeup:
            print(f"{manager}: waiting on a write-up.")
            continue
        if not front.exists():
            print(f"{manager}: no front yet ({front.name}); drawing the back anyway.")
        length = len(writeup) + len(quote)
        if length > MAX_WRITEUP_CHARS:
            print(f"{manager}: write-up and quote are {length} characters (limit {MAX_WRITEUP_CHARS}); skipped.")
            continue
        numbers = card_numbers(stats, manager, year)
        draw_back(back, manager, team, s["seed"], year, writeup, quote, quote_by, numbers)
        print(f"Wrote {back.name}: {numbers}")


if __name__ == "__main__":
    main()
