// Special trading cards: end-of-season awards and the postseason
// collection. These are finished artwork (front and back), not built from
// stats.json, so each one is listed here by hand once its images exist.
//
// Images live in images/cards/awards/:
//   <file>-front.jpg and <file>-back.jpg
// frontOnly: true shows just the front here (no flip), for a card with no back.
// seasonBack: {rank, writeup, footer} flips to that season's regular back
// (the rank's template and game list) with a write-up and a footer.
// A missing front shows a plain stand-in with the award and manager name.
//
// Not released yet: a base set listed in UNRELEASED_SEASONS, or a special
// card with preview: true, is left off the page unless the URL has
// ?preview=1 (works on either site). Remove the flag to release it.
//
// Sections are shown in CARD_SECTIONS order for each season, after that
// season's regular-season cards. Within Special Inserts, awards
// follow AWARD_ORDER. To add a new kind of card, add its section or award
// here.
//
// menu: the section's name in the page's Cards menu, which lists sections
// in CARD_MENU_ORDER.

const CARD_SECTIONS = [
  { id: "regular", title: "Regular Season", menu: "Regular Season" },
  { id: "recognition", title: "Special Inserts", menu: "Special Inserts" },
  { id: "postseason", title: "Post Season Collection", menu: "Post Season" },
];

const CARD_MENU_ORDER = ["regular", "postseason", "recognition"];

const AWARD_ORDER = ["Points Champion", "Division Champion", "Last Place"];

const UNRELEASED_SEASONS = [2025];

const SPECIAL_CARDS = [
  { year: 2023, section: "recognition", award: "Points Champion", manager: "Greg Wigton",
    file: "points-champion-2023-greg-wigton" },
  { year: 2024, section: "recognition", award: "Points Champion", manager: "Carl Bruce",
    file: "points-champion-2024-carl-bruce" },
  { year: 2025, section: "recognition", award: "Points Champion", manager: "Greg Wigton",
    file: "points-champion-2025-greg-wigton" },
  { year: 2025, section: "recognition", award: "Division Champion", manager: "Blake Pratt",
    file: "division-champion-2025-blake-pratt" },
  { year: 2025, section: "recognition", award: "Division Champion", manager: "Greg Wigton",
    file: "division-champion-2025-greg-wigton" },
  { year: 2025, section: "recognition", award: "Last Place", manager: "Daniel Bahamonde",
    file: "last-place-2025-daniel-bahamonde", preview: true },
  { year: 2026, section: "recognition", award: "Points Champion", manager: "Blake Pratt",
    file: "points-champion-2026-blake-pratt" },
  // Division Champion backs: drawn by scripts/division_cards.py from
  // scripts/division_writeups.json on the reusable frame in assets/.
  { year: 2026, section: "recognition", award: "Division Champion", manager: "Blake Pratt",
    file: "division-champion-2026-blake-pratt" },
  { year: 2026, section: "recognition", award: "Division Champion", manager: "Eddie McCumiskey",
    file: "division-champion-2026-eddie-mccumiskey" },
  // Back: the regular 2026 back for 12th place, with a write-up instead of
  // the stats (facts checked against the 2026 game log).
  { year: 2026, section: "recognition", award: "Last Place", manager: "Kevin Mallon",
    file: "last-place-2026-kevin-mallon",
    seasonBack: {
      rank: 12,
      writeup: "Kevin finished last at 2-12 with the league's fewest points, averaging "
        + "86.01 a week, 21.98 below the league average. He opened 0-8, failed to reach "
        + "100 points in 11 of 14 games and had last place locked up by Week 12.",
      footer: "Special Insert: Last Place - 2026",
    } },
  // Paintball parallel of the 2025 Last Place card, issued in the 2026 set.
  { year: 2026, section: "recognition", award: "Paintball Parallel", manager: "Daniel Bahamonde",
    file: "punishment-2026-daniel-bahamonde", preview: true },
  // Playoff inserts: backs drawn by scripts/playoff_cards.py from
  // scripts/playoff_writeups.json.
  { year: 2026, section: "postseason", award: "#1 Seed", manager: "Blake Pratt",
    file: "playoffs-2026-blake-pratt" },
  { year: 2026, section: "postseason", award: "#2 Seed", manager: "Eddie McCumiskey",
    file: "playoffs-2026-eddie-mccumiskey" },
  { year: 2026, section: "postseason", award: "#3 Seed", manager: "Daniel Bahamonde",
    file: "playoffs-2026-daniel-bahamonde" },
  { year: 2026, section: "postseason", award: "#4 Seed", manager: "Greg Wigton",
    file: "playoffs-2026-greg-wigton" },
  { year: 2026, section: "postseason", award: "#5 Seed", manager: "Brian Harris",
    file: "playoffs-2026-brian-harris" },
  { year: 2026, section: "postseason", award: "#6 Seed", manager: "Josh Davis",
    file: "playoffs-2026-josh-davis" },
];
