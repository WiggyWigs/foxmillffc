"""Draw the backs of the Division Champion insert trading cards.

The back is the same every year: the platinum frame in
assets/division-back-frame.jpg with the league trophy
(assets/division-trophy.png) at 75% in the lower part of the card. The
trophy art has a blank pillar; the script engraves the card's year and
DIVISION CHAMPION on it, so the same art works every season. This
script adds, for every manager listed under a season in
division_writeups.json:

  title     between the laurel branches ("Start Of A Dynasty")
  write-up  under the divider, centered (MAX_WRITEUP_CHARS at most)
  footer    "SPECIAL INSERT · DIVISION CHAMPION · <year>"

and writes images/cards/awards/division-champion-<year>-<first>-<last>-back.jpg.
Each entry in division_writeups.json is {"title", "writeup"}. The front
(-front.jpg) is supplied artwork.

It never overwrites a back that already exists; delete one to redraw it.

Usage: python division_cards.py
"""

import json
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

SCRIPT_DIR = Path(__file__).resolve().parent
SITE_DIR = SCRIPT_DIR.parent
WRITEUPS_PATH = SCRIPT_DIR / "division_writeups.json"
CARDS_DIR = SITE_DIR / "images" / "cards" / "awards"
ASSETS_DIR = SITE_DIR / "assets"
FRAME = ASSETS_DIR / "division-back-frame.jpg"
TROPHY = ASSETS_DIR / "division-trophy.png"
CINZEL = ASSETS_DIR / "Cinzel-Variable.ttf"
GARAMOND = ASSETS_DIR / "EBGaramond-Variable.ttf"

MAX_WRITEUP_CHARS = 450
TROPHY_OPACITY = 0.75

INK = (28, 28, 32)
FOOT_INK = (120, 120, 128)

# Zones measured on the 1060 x 1484 frame: (left, top, right, bottom).
TITLE = (250, 120, 810, 235)      # between the laurel branches
WRITEUP = (115, 322, 945, 610)    # under the divider
TROPHY_BOX = (0, 630, 1060, 1380)
FOOTER_Y = 1408


def _font(path, size, weight):
    f = ImageFont.truetype(str(path), size)
    f.set_variation_by_axes([weight])
    return f


def _tracked_width(draw, text, font, track):
    return sum(draw.textlength(c, font=font) for c in text) + track * (len(text) - 1)


def _draw_tracked(draw, cx, cy, text, font, track, fill):
    x = cx - _tracked_width(draw, text, font, track) / 2
    for c in text:
        draw.text((x, cy), c, font=font, fill=fill, anchor="lm")
        x += draw.textlength(c, font=font) + track


def _wrap(draw, text, font, width):
    lines, line = [], ""
    for word in text.split(" "):
        trial = f"{line} {word}".strip()
        if draw.textlength(trial, font=font) <= width or not line:
            line = trial
        else:
            lines.append(line)
            line = word
    return lines + [line]


def _engrave(trophy, year):
    """Raised silver lettering on the trophy's pillar, like the original
    artwork: the year, a divider, DIVISION CHAMPION, a divider. Coordinates
    are on the 1024 x 1536 trophy image."""
    w, h = trophy.size
    mask = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(mask)
    cx = w / 2
    d.text((cx, 1010), str(year), font=_font(CINZEL, 118, 700), fill=255, anchor="mm")
    for y in (1110, 1318):
        d.line((cx - 180, y, cx - 22, y), fill=255, width=4)
        d.line((cx + 22, y, cx + 180, y), fill=255, width=4)
        d.polygon([(cx, y - 11), (cx + 11, y), (cx, y + 11), (cx - 11, y)], fill=255)
    f = _font(CINZEL, 66, 700)
    d.text((cx, 1180), "DIVISION", font=f, fill=255, anchor="mm")
    d.text((cx, 1252), "CHAMPION", font=f, fill=255, anchor="mm")

    shadow = Image.new("RGBA", (w, h), (10, 10, 12, 0))
    shadow.putalpha(mask.filter(ImageFilter.GaussianBlur(3)).point(lambda v: round(v * 0.8)))
    trophy.alpha_composite(shadow, (3, 5))
    # Metal: bright at the top of each letter, darker toward the bottom.
    band = Image.new("L", (w, h), 0)
    for top, bottom in ((950, 1070), (1145, 1290)):
        band.paste(Image.linear_gradient("L").resize((w, bottom - top)), (0, top))
    metal = Image.merge("RGB", [band.point(lambda v: round(250 - v * 0.45))] * 3).convert("RGBA")
    metal.putalpha(mask)
    trophy.alpha_composite(metal)
    edge = Image.new("RGBA", (w, h), (255, 255, 255, 0))
    edge.putalpha(mask.filter(ImageFilter.FIND_EDGES).point(lambda v: round(v * 0.6)))
    trophy.alpha_composite(edge, (-1, -1))
    return trophy


def _template(year):
    img = Image.open(FRAME).convert("RGBA")
    trophy = _engrave(Image.open(TROPHY).convert("RGBA"), year)
    trophy = trophy.crop(trophy.getchannel("A").getbbox())
    l, t, r, b = TROPHY_BOX
    scale = min((r - l) / trophy.width, (b - t) / trophy.height)
    trophy = trophy.resize((round(trophy.width * scale), round(trophy.height * scale)), Image.LANCZOS)
    trophy.putalpha(trophy.getchannel("A").point(lambda v: round(v * TROPHY_OPACITY)))
    img.alpha_composite(trophy, ((l + r - trophy.width) // 2, b - trophy.height))
    return img


def draw_back(out_path, year, title, writeup):
    img = _template(year)
    d = ImageDraw.Draw(img)

    # Title: Cinzel, letter-spaced, as large as fits between the laurels.
    tl, tt, tr, tb = TITLE
    text = title.upper()
    size = 56
    while size > 24:
        f = _font(CINZEL, size, 700)
        track = size * 0.12
        if _tracked_width(d, text, f, track) <= tr - tl:
            break
        size -= 2
    _draw_tracked(d, (tl + tr) / 2, (tt + tb) / 2, text, f, track, INK)

    # Write-up: EB Garamond, centered in its zone, shrunk until it fits.
    wl, wt, wr, wb = WRITEUP
    size = 36
    while size > 20:
        f = _font(GARAMOND, size, 500)
        lines = _wrap(d, writeup, f, wr - wl)
        lh = round(size * 1.3)
        if len(lines) * lh <= wb - wt:
            break
        size -= 1
    y = wt + (wb - wt - len(lines) * lh) / 2 + lh / 2
    for line in lines:
        d.text(((wl + wr) / 2, y), line, font=f, fill=INK, anchor="mm")
        y += lh

    _draw_tracked(d, img.width / 2, FOOTER_Y, f"SPECIAL INSERT · DIVISION CHAMPION · {year}",
                  _font(CINZEL, 20, 600), 3, FOOT_INK)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(out_path, quality=92)


def _slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def main():
    seasons = json.loads(WRITEUPS_PATH.read_text())
    for year, champs in sorted(seasons.items()):
        for manager, entry in champs.items():
            base = CARDS_DIR / f"division-champion-{year}-{_slug(manager)}"
            front, back = base.with_name(base.name + "-front.jpg"), base.with_name(base.name + "-back.jpg")
            title, writeup = entry.get("title", ""), entry.get("writeup", "")
            if back.exists():
                print(f"{back.name} exists; leaving it.")
                continue
            if not title or not writeup:
                print(f"{manager} {year}: waiting on a title and write-up.")
                continue
            if len(writeup) > MAX_WRITEUP_CHARS:
                print(f"{manager} {year}: write-up is {len(writeup)} characters (limit {MAX_WRITEUP_CHARS}); skipped.")
                continue
            if not front.exists():
                print(f"{manager} {year}: no front yet ({front.name}); drawing the back anyway.")
            draw_back(back, year, title, writeup)
            print(f"Wrote {back.name}")


if __name__ == "__main__":
    main()
