// Dynasties: the section at the bottom of the Hall of Champions page.
//
// Rules: docs/LEAGUE_RULES.md, section 11. Everything is worked out from
// the game log in stats.json on each page load; nothing is typed in.
//
// NOT RELEASED YET. The section stays off the page unless the URL has
// ?preview=1 (same as the trading cards). Set DYNASTY_RELEASED to true
// to release it.
const DYNASTY_RELEASED = false;

const DYNASTY = {
  points: { champion: 6, runnerUp: 4, playoffs: 2, pointsTitle: 3, division: 2, pointsSecond: 1 },
  penalties: { 10: -1, 11: -2, 12: -3 },
  repeatTitle: 4, // for each championship after the first in the span
  bar: 20,
  spans: [3, 4],
  minTitles: 1,
  minPlayoffs: 3,
};
const DYNASTY_REGULAR_GAMES = 14;
const EMPTY_SEASON = { points: 0, finish: null, playoffs: false, division: false, pointsRank: null, place: null };

function seasonPoints(s) {
  const p = DYNASTY.points;
  let n = 0;
  if (s.finish === "champion") n += p.champion;
  else if (s.finish === "runnerUp") n += p.runnerUp;
  else if (s.playoffs) n += p.playoffs;
  if (s.pointsRank === 1) n += p.pointsTitle;
  if (s.pointsRank === 2) n += p.pointsSecond;
  if (s.division) n += p.division;
  return n + (DYNASTY.penalties[s.place] || 0);
}

// Final regular-season order: win % (a tie is a game without a win), then
// head-to-head between the tied managers, then points (rules, section 5).
function finalStandings(regular) {
  const t = {};
  const row = (m) => (t[m] = t[m] || { manager: m, wins: 0, games: 0, points: 0 });
  regular.forEach((g) => {
    const a = row(g.away_manager), h = row(g.home_manager);
    a.games++; h.games++;
    a.points += g.away_score; h.points += g.home_score;
    if (!g.tie) row(g.winner).wins++;
  });
  const groups = {};
  Object.values(t).forEach((r) => {
    const pct = (r.wins / r.games).toFixed(6);
    (groups[pct] = groups[pct] || []).push(r);
  });
  return Object.keys(groups).sort((x, y) => y - x).flatMap((pct) => {
    const tied = groups[pct];
    if (tied.length === 1) return tied;
    const h2h = new Map(tied.map((r) => [r, 0]));
    let resolved = true;
    tied.forEach((a, i) => tied.slice(i + 1).forEach((b) => {
      const met = regular.filter((g) => !g.tie &&
        [g.away_manager, g.home_manager].includes(a.manager) &&
        [g.away_manager, g.home_manager].includes(b.manager));
      const aWins = met.filter((g) => g.winner === a.manager).length;
      const bWins = met.length - aWins;
      if (aWins === bWins) resolved = false;
      else h2h.set(aWins > bWins ? a : b, h2h.get(aWins > bWins ? a : b) + 1);
    }));
    if (resolved && new Set(h2h.values()).size === tied.length) {
      return tied.sort((a, b) => h2h.get(b) - h2h.get(a));
    }
    return tied.sort((a, b) => b.points - a.points);
  });
}

// { year, complete, managers: { name: season } }, or null until the
// playoff field is known. complete is false until the championship is played.
function scoreSeason(games, year, postseason) {
  const season = games.filter((g) => g.year === year);
  const regular = season.filter((g) => g.game_type === "Regular");
  const standings = finalStandings(regular);
  if (!standings.length || standings.some((r) => r.games < DYNASTY_REGULAR_GAMES)) return null;

  const inRound = (type) => new Set(season.filter((g) => g.game_type === type)
    .flatMap((g) => [g.away_manager, g.home_manager]));
  const quarters = inRound("Quarterfinal"), semis = inRound("Semifinal");
  const title = season.find((g) => g.game_type === "Championship");

  // Division winners are the two teams with a first-round bye. Once the
  // semifinals are played that's anyone who skipped the quarterfinals;
  // before that, the top two seeds.
  let field, byes;
  if (semis.size === 4) {
    field = new Set([...quarters, ...semis]);
    byes = new Set([...semis].filter((m) => !quarters.has(m)));
  } else if (postseason && postseason.season === year && (postseason.seeds || []).length === 6) {
    field = new Set(postseason.seeds.map((s) => s.manager));
    byes = new Set(postseason.seeds.filter((s) => s.seed <= 2).map((s) => s.manager));
  } else {
    return null;
  }

  const byPoints = [...standings].sort((a, b) => b.points - a.points).map((r) => r.manager);
  const managers = {};
  standings.forEach((r, i) => {
    const m = r.manager;
    const s = {
      playoffs: field.has(m),
      division: byes.has(m),
      finish: !title || title.tie ? null
        : title.winner === m ? "champion" : title.loser === m ? "runnerUp" : null,
      pointsRank: byPoints.indexOf(m) + 1,
      place: i + 1,
    };
    s.points = seasonPoints(s);
    managers[m] = s;
  });
  return { year, complete: Boolean(title), managers };
}

// The best passing span of three or four seasons ending in `year`, using
// only seasons after `after` (where the manager's last dynasty ended).
function bestSpan(seasonOf, year, firstYear, after) {
  let best = null;
  DYNASTY.spans.forEach((length) => {
    const start = year - length + 1;
    if (start < firstYear || start <= after) return;
    const seasons = Array.from({ length }, (_, i) => seasonOf(start + i));
    const span = {
      start, end: year,
      points: seasons.reduce((n, s) => n + s.points, 0),
      titles: seasons.filter((s) => s.finish === "champion").length,
      playoffs: seasons.filter((s) => s.playoffs).length,
    };
    span.bonus = DYNASTY.repeatTitle * Math.max(0, span.titles - 1);
    span.points += span.bonus;
    const passes = span.points >= DYNASTY.bar && span.titles >= DYNASTY.minTitles &&
      span.playoffs >= DYNASTY.minPlayoffs;
    if (passes && (!best || span.points > best.points)) best = span;
  });
  return best;
}

// Every dynasty in league history: { manager, start, after, lastPassed, status, span }.
// status is "active", "pressure" (failed once: the grace year) or "ended".
function findDynasties(seasons) {
  if (!seasons.length) return [];
  const firstYear = seasons[0].year;
  const byYear = new Map(seasons.map((s) => [s.year, s]));
  const names = new Set(seasons.flatMap((s) => Object.keys(s.managers)));
  const all = [];
  names.forEach((manager) => {
    const seasonOf = (y) => (byYear.get(y) && byYear.get(y).managers[manager]) || EMPTY_SEASON;
    let current = null, after = firstYear - 1;
    seasons.forEach(({ year, complete }) => {
      const span = bestSpan(seasonOf, year, firstYear, after);
      if (span) {
        if (!current) {
          current = { manager, start: span.start, after };
          all.push(current);
        }
        Object.assign(current, { lastPassed: year, status: "active", span });
      } else if (current && complete) {
        // Playoff games only add points, so a pass can't be undone before
        // the championship, but a fail isn't final until it's played.
        if (current.status === "pressure") {
          current.status = "ended";
          after = current.lastPassed;
          current = null;
        } else {
          current.status = "pressure";
        }
      }
    });
  });
  return all;
}

// What a manager needs next season to pass again, found by trying every
// season they could have. Returns a sentence.
function nextSeasonNeeds(d, seasons) {
  const firstYear = seasons[0].year;
  const next = seasons[seasons.length - 1].year + 1;
  const byYear = new Map(seasons.map((s) => [s.year, s]));
  const outcomes = [];
  const tryOne = (s) => {
    s.points = seasonPoints(s);
    const seasonOf = (y) => (y === next ? s
      : (byYear.get(y) && byYear.get(y).managers[d.manager]) || EMPTY_SEASON);
    outcomes.push({ s, ok: Boolean(bestSpan(seasonOf, next, firstYear, d.after)) });
  };
  [1, 2, null].forEach((pointsRank) => {
    [null, "runnerUp", "champion"].forEach((finish) => [false, true].forEach((division) =>
      tryOne({ playoffs: true, division, finish, pointsRank, place: null })));
    [7, 8, 9, 10, 11, 12].forEach((place) =>
      tryOne({ playoffs: false, division: false, finish: null, pointsRank, place }));
  });
  const wins = outcomes.filter((o) => o.ok).map((o) => o.s);
  if (!wins.length) return `Nothing they do in ${next} can pass the test.`;

  const missed = wins.filter((s) => !s.playoffs && s.pointsRank === null);
  if (missed.length) {
    const worst = Math.max(...missed.map((s) => s.place));
    return worst === 12 ? `Passes in ${next} no matter what.` : `Passes in ${next} by finishing ${worst}th or better.`;
  }
  const least = (list) => Math.min(...list.map((s) => s.points));
  if (wins.every((s) => s.finish === "champion")) {
    const extra = least(wins) - DYNASTY.points.champion;
    return `Has to win the ${next} championship` +
      (extra > 0 ? `, plus at least ${extra} more point${extra === 1 ? "" : "s"}.` : ".");
  }
  // A championship can also earn the repeat-title bonus, so it may be
  // enough when the same number of points earned another way isn't.
  const n = least(wins.filter((s) => s.finish !== "champion"));
  const titles = wins.filter((s) => s.finish === "champion");
  const orTitle = titles.length && least(titles) < n
    ? `, or win the championship${least(titles) > DYNASTY.points.champion
      ? ` plus at least ${least(titles) - DYNASTY.points.champion} more` : ""}` : "";
  if (wins.some((s) => !s.playoffs)) return `Needs at least ${n} points in ${next}${orTitle}.`;
  return n <= DYNASTY.points.playoffs ? `Has to make the playoffs in ${next}.`
    : `Has to make the playoffs in ${next} and earn at least ${n} points${orTitle}.`;
}

function seasonResults(s, complete) {
  const out = [];
  if (s.finish === "champion") out.push("Champion");
  else if (s.finish === "runnerUp") out.push("Runner-up");
  else if (s.playoffs) out.push(complete ? "Playoffs" : "Playoffs (in progress)");
  if (s.division) out.push("Division title");
  if (s.pointsRank === 1) out.push("Points title");
  if (s.pointsRank === 2) out.push("2nd in points");
  if (!s.playoffs) out.push(s.place ? `Finished ${s.place}th` : "Not in the league");
  return out.join(" · ");
}

function dynastyCard(d, seasons) {
  const last = seasons[seasons.length - 1];
  const ended = d.status === "ended";
  const years = ended ? `${d.start}–${d.lastPassed}` : `${d.start}–present`;
  const run = seasons.filter((s) => s.year >= d.start && (!ended || s.year <= d.lastPassed));
  const rows = run.map(({ year, complete, managers }) => {
    const s = managers[d.manager] || EMPTY_SEASON;
    return `<tr><td>${year}</td><td>${seasonResults(s, complete)}</td>
      <td>${String(s.points).replace("-", "−")}</td></tr>`;
  }).join("");
  // The total is for the scoring span, which can be shorter than the whole run.
  const { start, end, bonus, points } = d.span;
  const wholeRun = start === run[0].year && end === run[run.length - 1].year;
  const bonusRow = bonus ? `<tr><td></td><td>Repeat championship bonus</td><td>+${bonus}</td></tr>` : "";
  const needs = ended ? "" : last.complete ? nextSeasonNeeds(d, seasons)
    : `What it takes to last through ${last.year + 1} will show here after the ${last.year} championship.`;
  return `<article class="dynasty-card${ended ? " is-ended" : ""}">
    <h3 class="dynasty-name">${d.manager}</h3>
    <p class="dynasty-years">${years}</p>
    ${d.status === "pressure" ? '<p class="dynasty-pressure">Under Pressure</p>' : ""}
    <table class="dynasty-table">
      <thead><tr><th>Season</th><th>Result</th><th>Points</th></tr></thead>
      <tbody>${rows}</tbody>
      <tfoot>${bonusRow}<tr><td></td><td>${wholeRun ? "Total" : `Total, ${start}–${end}`}</td><td>${points}</td></tr></tfoot>
    </table>
    ${needs ? `<p class="dynasty-needs">${needs}</p>` : ""}
  </article>`;
}

function buildDynastySeasons(data) {
  const years = [...new Set(data.games.map((g) => g.year))].sort((a, b) => a - b);
  return years.map((y) => scoreSeason(data.games, y, data.postseason)).filter(Boolean);
}

async function loadDynasties() {
  const section = document.getElementById("dynasties");
  const preview = new URLSearchParams(location.search).has("preview");
  if (!section || !(DYNASTY_RELEASED || preview)) return;
  let data;
  try {
    const res = await fetch("data/stats.json");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    data = await res.json();
  } catch (err) {
    console.error("Couldn't load stats.json:", err.message);
    return;
  }
  const seasons = buildDynastySeasons(data);
  const all = findDynasties(seasons);
  const alive = all.filter((d) => d.status !== "ended").sort((a, b) => b.span.points - a.span.points);
  const fallen = all.filter((d) => d.status === "ended").sort((a, b) => b.lastPassed - a.lastPassed);
  const cards = (list) => `<div class="dynasty-grid">${list.map((d) => dynastyCard(d, seasons)).join("")}</div>`;
  document.getElementById("dynasty-list").innerHTML =
    (alive.length ? cards(alive) : '<p class="dynasty-none">No one holds a dynasty right now.</p>') +
    (fallen.length ? `<h3 class="dynasty-subhead">Fallen Dynasties</h3>${cards(fallen)}` : "");
  section.hidden = false;
}

if (typeof document !== "undefined") {
  document.addEventListener("DOMContentLoaded", loadDynasties);
} else {
  module.exports = { buildDynastySeasons, findDynasties, nextSeasonNeeds, scoreSeason, seasonPoints };
}
