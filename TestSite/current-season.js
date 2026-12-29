// Current Season page — three sections (streaks, power rankings,
// standings), all reading from the same stats.json fetch. Power
// rankings and standings are fully precomputed in ingest_csv.py;
// streaks rendering does light client-side formatting only.

document.addEventListener("DOMContentLoaded", async () => {
  setupBoxScoreModal();
  setupStreakModal();
  setupHonorableMentionModal();
  setupHighestScoringPlayerModal();
  setupLowestScoringTeamModal();
  setupWeekInHistoryModal();
  let data;
  try {
    const res = await fetch("data/stats.json");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    data = await res.json();
  } catch (err) {
    document.getElementById("recap-previous-wrap").innerHTML =
      `<p class="load-state">Couldn't load stats.json (${escapeHtml(err.message)}).</p>`;
    document.getElementById("power-wrap").innerHTML = "";
    document.getElementById("standings-wrap").innerHTML = "";
    return;
  }

  // The sections hide, fill and move parts of the page, so changing weeks
  // starts again from a copy of the untouched page.
  blankPanel = document.querySelector("main .panel").cloneNode(true);
  // A link to an earlier week goes straight there.
  if (!(await setupWeekPicker(data))) renderPage(data);
});

let blankPanel = null;

function renderPage(data) {
  const pageHeader = document.getElementById("page-season-header");
  const season = data.power_rankings?.season || data.current_streaks?.season
    || data.current_standings?.season;
  if (season && pageHeader) {
    pageHeader.textContent = `${season} Season`;
  }

  // Each section renders independently — one section's bug should
  // never take down the rest of the page.
  const sections = [renderRecap, renderStandings, renderPlayoffProbability, renderPlayoffPaths, renderPowerRankings, renderRecordBooks, renderWeekBadges, renderPostSeason, renderPointsChampion];
  for (const renderFn of sections) {
    try {
      renderFn(data);
    } catch (err) {
      console.error(`${renderFn.name} failed:`, err);
    }
  }
}

// --- Week menu ---
// Every saved week in data/weeks/ (scripts/archive_week.py) is a copy of
// that week's stats.json, so an earlier week is this same page drawn from
// that file. ?week=2026-09 in the URL links to one. Weeks 15-17 are the
// playoff rounds. With no archive, the menu stays hidden.

// "2026-16": the last week with games in a stats.json (same as the script).
function weekKey(data) {
  let best = null;
  for (const g of data.games || []) {
    const w = String(g.week);
    const n = Number(g.year) * 100 + (w.startsWith("P") ? 14 + Number(w.slice(1)) : Number(w));
    if (best === null || n > best) best = n;
  }
  return best === null ? null : `${Math.floor(best / 100)}-${String(best % 100).padStart(2, "0")}`;
}

function resetPanel() {
  const panel = document.querySelector("main .panel");
  const picker = document.getElementById("week-picker");
  const fresh = blankPanel.cloneNode(true);
  fresh.querySelector("#week-picker").replaceWith(picker);   // keep the live menu
  panel.replaceChildren(...fresh.childNodes);
}

// Fills the menu. Returns true if it drew an earlier week from the URL.
async function setupWeekPicker(current) {
  let weeks;
  try {
    const res = await fetch("data/weeks/index.json");
    if (!res.ok) return false;
    weeks = await res.json();
  } catch {
    return false;
  }
  const currentKey = weekKey(current);
  const past = weeks.filter((w) => w.key !== currentKey);
  if (!currentKey || !past.length) return false;

  const PLAYOFFS = { 15: "Quarterfinals", 16: "Semifinals", 17: "Championship" };
  const [curSeason, curWeek] = currentKey.split("-").map(Number);
  const curLabel = PLAYOFFS[curWeek] || `Week ${curWeek}`;
  const select = document.getElementById("week-select");
  const note = document.getElementById("week-note");
  const seasons = [...new Set([curSeason, ...past.map((w) => w.season)])];
  const options = (season) => (season === curSeason
    ? `<option value="${currentKey}">${escapeHtml(curLabel)} (current)</option>` : "")
    + past.filter((w) => w.season === season)
        .map((w) => `<option value="${escapeHtml(w.key)}">${escapeHtml(w.label)}</option>`).join("");
  select.innerHTML = seasons.length === 1 ? options(curSeason)
    : seasons.map((s) => `<optgroup label="${s}">${options(s)}</optgroup>`).join("");
  document.getElementById("week-picker").hidden = false;

  const loaded = new Map([[currentKey, current]]);
  let showing = currentKey;
  let request = 0;

  // Draws a week. False if its file couldn't be loaded.
  async function show(key) {
    const mine = ++request;
    if (!loaded.has(key)) {
      try {
        const res = await fetch(`data/weeks/${key}.json`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        loaded.set(key, await res.json());
      } catch {
        if (mine !== request) return true;
        select.value = showing;
        note.textContent = "Couldn't load that week.";
        note.hidden = false;
        return false;
      }
    }
    if (mine !== request) return true;   // a newer choice took over
    const data = loaded.get(key);
    showing = key;
    select.value = key;
    resetPanel();
    renderPage(data);
    const published = key !== currentKey && data.last_updated
      ? new Date(`${data.last_updated}T12:00:00`) : null;
    note.hidden = !published;
    note.textContent = published ? `As published ${published.toLocaleDateString("en-US",
      { month: "long", day: "numeric", year: "numeric" })}` : "";
    return true;
  }

  select.addEventListener("change", async () => {
    if (!(await show(select.value))) return;
    const url = new URL(location.href);
    if (showing === currentKey) url.searchParams.delete("week");
    else url.searchParams.set("week", showing);
    history.replaceState(null, "", url);
  });

  const wanted = new URLSearchParams(location.search).get("week");
  return past.some((w) => w.key === wanted) ? show(wanted) : false;
}

function renderRecap(data) {
  const recap = data.weekly_recap || {};

  const prevHeading = document.getElementById("recap-previous-heading");
  // Quarterfinals / Semifinals just played: every game gets its own recap
  // in place of the single Impact Game.
  if (Array.isArray(recap.playoff_recaps) && recap.playoff_recaps.length) {
    if (prevHeading) {
      prevHeading.textContent = recap.playoff_round === "Semifinal"
        ? "Semifinal Game Recaps" : `${recap.playoff_round}s - Recaps`;
    }
    const sub = document.getElementById("recap-previous-subtitle");
    if (sub) sub.style.display = "none";
    const score = (n) => Number(n).toFixed(2);
    document.getElementById("recap-previous-wrap").innerHTML = recap.playoff_recaps.map((r) => `
      <div class="playoff-recap">
        <p class="recap-matchup-subtitle">${escapeHtml(r.away_team)} ${score(r.away_score)} vs ${escapeHtml(r.home_team)} ${score(r.home_score)}</p>
        ${r.text ? `<p class="recap-text">${escapeHtml(r.text)}</p>`
                 : `<p class="load-state">Recap not available.</p>`}
      </div>`).join("");
  } else {
    if (prevHeading && recap.previous_weekend_week != null) {
      prevHeading.textContent = `Week ${recap.previous_weekend_week} - Impact Game`;
    }

    const prevSubtitle = document.getElementById("recap-previous-subtitle");
    if (prevSubtitle && recap.previous_weekend_away_team && recap.previous_weekend_home_team) {
      prevSubtitle.textContent = `${recap.previous_weekend_away_team} vs ${recap.previous_weekend_home_team}`;
    }

    const prevWrap = document.getElementById("recap-previous-wrap");
    if (recap.previous_weekend) {
      prevWrap.innerHTML = `<p class="recap-text">${recap.previous_weekend}</p>`;
    } else {
      prevWrap.innerHTML = `<p class="load-state">No recap yet — check back after this week's games.</p>`;
    }
  }

  const gotwHeading = document.getElementById("recap-gotw-heading");
  if (gotwHeading && recap.game_of_the_week_week != null) {
    gotwHeading.textContent = `Week ${recap.game_of_the_week_week} - Game of the Week`;
  }

  const gotwSubtitle = document.getElementById("recap-gotw-subtitle");
  if (gotwSubtitle && recap.game_of_the_week_away_team && recap.game_of_the_week_home_team) {
    gotwSubtitle.textContent = `${recap.game_of_the_week_away_team} vs ${recap.game_of_the_week_home_team}`;
  }

  const gotwWrap = document.getElementById("recap-gotw-wrap");
  if (recap.game_of_the_week) {
    gotwWrap.innerHTML = `<p class="recap-text">${recap.game_of_the_week}</p>`;
  } else {
    gotwWrap.innerHTML = `<p class="load-state">No preview yet — check back closer to kickoff.</p>`;
  }

  renderCallouts(recap.callouts || {}, data.current_highest_scoring_players, data.current_lowest_scoring_teams);
  renderAnalyticsDeepDive(data.week_in_history);
  renderPrimeTimeMatchup(data.prime_time_matchup, data);
  renderStatOfTheWeek(data.stat_of_the_week);
  renderHalfwayPoint(data.halfway_point);
  renderBoxScores(recap.box_scores || []);
  renderHonorableMention(recap);
}

// "Week N Badges": every trading card badge added or increased in the
// most recent week (weekBadgeHighlights in badges.js). Each row links to
// the Trading Cards page. Hidden when nothing was earned that week, or
// when the badge data isn't there yet.
function renderWeekBadges(data) {
  const divider = document.getElementById("week-badges-divider");
  const section = document.getElementById("week-badges-section");
  const list = document.getElementById("week-badges-list");
  const pc = data.player_cards;
  const season = pc?.seasons?.[pc.current_season];
  if (!section || !list || !season || typeof weekBadgeHighlights !== "function") return;
  // Cards lock after Week 14: no badge section in playoff weeks.
  if (data.weekly_recap?.playoff_round) return;

  const week = season.through_week;
  const rows = weekBadgeHighlights(season, week);
  if (!rows.length) return;

  document.getElementById("week-badges-heading").textContent = `Week ${week} Badges`;
  // 1-3 badges: one column. 4 or more: two columns, so the section
  // stays short (phones always get one column; see .wb-two in styles.css).
  list.classList.toggle("wb-two", rows.length >= 4);
  list.innerHTML = rows.map((r) => {
    const meta = BADGES[r.badge.id] || { name: r.badge.id, file: "" };
    const tag = r.isNew ? "New" : r.change;
    return `
      <a class="wb-row" href="trading-cards.html">
        <img class="wb-icon" src="images/badges/${meta.file}" alt="" onerror="this.style.visibility='hidden'">
        <span class="wb-text">
          <span class="wb-title"><strong>${escapeHtml(r.manager)}</strong> · ${escapeHtml(meta.name)}
            <span class="wb-tag${r.isNew ? " is-new" : ""}">${escapeHtml(tag)}</span></span>
          <span class="wb-line">${r.line.replace(/^Week \d+: /, "")}</span>
        </span>
      </a>`;
  }).join("");

  section.style.display = "";
  if (divider) divider.style.display = "";
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

// Stat of the Week — a big number plus a short narrative, both written
// by ingest_csv.py (compute_stat_of_the_week). The section hides
// entirely on weeks where no stat is defined/applicable. The "this
// year" manager names are rendered here (not baked into the narrative
// string) specifically so each one can be colored separately.
function renderStatOfTheWeek(stat) {
  const divider = document.getElementById("stat-divider");
  const section = document.getElementById("stat-section");
  const valueEl = document.getElementById("stat-value");
  const textEl = document.getElementById("stat-narrative");
  if (!section || !valueEl || !textEl) return;

  if (!stat || stat.value == null) {
    section.style.display = "none";
    if (divider) divider.style.display = "none";
    return;
  }

  valueEl.textContent = `${stat.value}${stat.value_suffix ?? "%"}`;

  const teams = Array.isArray(stat.this_year_teams) ? stat.this_year_teams : [];
  const parts = [escapeHtml(stat.narrative || "")];
  const label = stat.teams_label || `Managers that are ${stat.record_label || ""} this year`;
  if (teams.length) {
    const names = teams.map((t) => `<span class="stat-of-week-manager">${escapeHtml(t)}</span>`).join("\n");
    parts.push(`${escapeHtml(label)}:\n${names}`);
  } else if (stat.teams_label) {
    parts.push(`${escapeHtml(label)}: none.`);
  }
  if (stat.closing) parts.push(`\n${escapeHtml(stat.closing)}`);
  if (stat.footnote) parts.push(`<span class="stat-of-week-footnote">${escapeHtml(stat.footnote)}</span>`);
  textEl.innerHTML = parts.join("\n");

  section.style.display = "";
  if (divider) divider.style.display = "";
}

// "#1 vs #2 Breakdown" — only in a week where #1 plays #2 (from Week 6
// on): a short head-to-head comparison (h2hComparisonHtml in
// h2h-table.js, the Head-to-Head page's tables, trimmed), then the #1 vs
// #2 write-up from ingest_csv.py (compute_prime_time_matchup). Its own
// section, so the Stat of the Week below still runs as normal.
const PRIME_TIME_OVERALL_ROWS = ["Overall Record", "R/S Average Score", "Playoffs Made", "Championships"];

function renderPrimeTimeMatchup(pt, data) {
  const divider = document.getElementById("prime-time-divider");
  const section = document.getElementById("prime-time-section");
  if (!section) return;
  const ready = pt && pt.first && pt.second && data.h2h_summary
    && data.h2h_summary[pt.first] && data.h2h_summary[pt.second]
    && typeof h2hComparisonHtml === "function";
  if (!ready) {
    section.style.display = "none";
    if (divider) divider.style.display = "none";
    return;
  }

  document.getElementById("prime-time-subtitle").textContent = `#1 ${pt.first} vs #2 ${pt.second}`;
  document.getElementById("prime-time-h2h").innerHTML = h2hComparisonHtml(
    data, pt.first, pt.second, {
      heading: (t) => `<h4 class="h2h-games-heading">${escapeHtml(t)}</h4>`,
      dividerClass: "recap-thin-divider",
      overallRowsShown: PRIME_TIME_OVERALL_ROWS,
      overallTableClass: "pt-overall-table",
      showGames: false,
    });

  const parts = [escapeHtml(pt.narrative || "")];
  if (pt.closing) parts.push(`\n${escapeHtml(pt.closing)}`);
  document.getElementById("prime-time-narrative").innerHTML = parts.join("\n");

  section.style.display = "";
  if (divider) divider.style.display = "";
}

// "The Halfway Point" — a one-time section, published only the week
// after Week 7 (scripts/halfway.py writes stats.json["halfway_point"]
// that week and removes it every other week).
function renderHalfwayPoint(hw) {
  const divider = document.getElementById("halfway-divider");
  const section = document.getElementById("halfway-section");
  const body = document.getElementById("halfway-body");
  if (!section || !body) return;
  if (!hw) {
    section.style.display = "none";
    if (divider) divider.style.display = "none";
    return;
  }

  const esc = escapeHtml;
  const who = (rows) => rows.map((r) => `<b>${esc(r.manager)}</b>`).join(" & ");
  const pct = (v) => `${v > 0 ? "+" : ""}${(v * 100).toFixed(1)}%`;
  const grid = (cards) => cards.length ? `<div class="callout-grid hw-grid">${cards.join("")}</div>` : "";
  const sub = (title) => `<h4 class="hw-sub">${esc(title)}</h4>`;
  const note = (text) => `<p class="recap-text hw-note">${text}</p>`;
  const parts = [];

  // Orange boxes are only for things that open a popup; everything else
  // is a plain label + sentence.
  const plain = (label, html) =>
    `<div class="sentence-item"><span class="sentence-label">${esc(label)}</span><p class="sentence-text">${html}</p></div>`;
  const plainList = (items) => items.length ? `<div class="hw-plain-list">${items.join("")}</div>` : "";
  const spots = (n, sign) => `${sign}${n} ${n === 1 ? "Spot" : "Spots"}`;
  const popups = {};

  // Rise and fall (past seasons): the leader is an orange box when there
  // are other notable entries for its popup, otherwise plain text.
  const rf = hw.rise_and_fall || { falls: [], rises: [] };
  const move = (e, verb) => `${e.year} · #${e.half_rank} at the halfway point, finished #${e.final_rank} and ${verb}`;
  const otherLine = (e, sign) =>
    `${e.year} ${esc(e.manager)}: #${e.half_rank} → #${e.final_rank} (${spots(e.spots, sign).toLowerCase()})`;
  const rfBox = (key, label, list, sign, verb, popTitle) => {
    const e = list[0];
    if (list.length < 2) {
      return { plain: plain(label, `<b>${esc(e.manager)}</b>, ${spots(e.spots, sign).toLowerCase()}. ${move(e, verb)}.`) };
    }
    popups[key] = { title: popTitle, lines: list.slice(1).map((x) => otherLine(x, sign)) };
    return { card: `
      <div class="callout-hm callout-hm-clickable" data-hw-pop="${key}">
        <span class="box-score-eyebrow">${esc(label)}</span>
        <div class="callout-hm-headline">${esc(e.manager)}</div>
        <div class="callout-hm-value">${spots(e.spots, sign)}</div>
        <div class="callout-hm-subtitle">${move(e, verb)}</div>
      </div>` };
  };
  parts.push(sub("Who will rise to the occasion and who will collapse under pressure"));
  const rfItems = [];
  if (rf.falls.length) rfItems.push(rfBox("falls", "Biggest Fall", rf.falls, "−", "missed the playoffs", "Other notable falls"));
  if (rf.rises.length) rfItems.push(rfBox("rises", "Biggest Rise", rf.rises, "+", "made the playoffs", "Other notable risers"));
  parts.push(grid(rfItems.filter((x) => x.card).map((x) => x.card)));
  parts.push(plainList(rfItems.filter((x) => x.plain).map((x) => x.plain)));
  if (!rfItems.length) parts.push(note("No past season has had a team rise into or fall out of the top 6 after the halfway point."));

  // Schedules Matter
  const sc = hw.schedules;
  if (sc) {
    parts.push(sub("Schedules Matter"));
    parts.push(plainList([
      plain("Unluckiest So Far", `${who(sc.hardest)}: ${pct(sc.hardest[0].schedule_difficulty)} Luck Factor.`),
      plain("Luckiest So Far", `${who(sc.easiest)}: ${pct(sc.easiest[0].schedule_difficulty)} Luck Factor.`),
    ]));
    const h = sc.history, t = (h.threshold * 100).toFixed(0);
    if (h.playoff_teams && h.lowest_playoff) {
      const z = pct(h.lowest_playoff.schedule_difficulty);
      const below = h.below_lowest_now.length
        ? h.below_lowest_now.map((r) => `${esc(r.manager)} (${pct(r.schedule_difficulty)})`).join(", ")
        : "none";
      const ofPlayoff = (k) => `${(100 * k / h.playoff_teams).toFixed(1)}%`;
      const average = h.playoff_teams - h.favorable - h.difficult;
      parts.push(note(
        `Of all the teams that have made the playoffs, at the halfway point:\n`
        + `${ofPlayoff(h.favorable)} had a favorable schedule (Luck Factor over +${t}%)\n`
        + `${ofPlayoff(h.difficult)} overcame a hard schedule (Luck Factor under −${t}%)\n`
        + `${ofPlayoff(average)} had an average schedule (Luck Factor was negligible)\n\n`
        + `No one with a Luck Factor under ${z} at the halfway point has ever made the playoffs.\n\n`
        + `Teams under ${z} right now: ${below}`));
    }
  }

  // Mid-season recognition
  const aw = hw.awards || {};
  const awardItems = [];
  if ((aw.most_consistent || []).length) {
    const r = aw.most_consistent[0];
    awardItems.push(plain("Most Consistent", `${who(aw.most_consistent)}: averaging ${r.average.toFixed(2)} points, give or take ${r.stdev.toFixed(2)} a week.`));
  }
  if ((aw.rock_bottom || []).length) {
    // One leader gets the Bob scratch-out; a tie just lists the managers.
    const rb = aw.rock_bottom, games = `${rb[0].count} ${rb[0].count === 1 ? "game" : "games"} under 75`;
    awardItems.push(plain("Rock Bottom", rb.length === 1
      ? `<b>Not Great <s>Bob</s> ${esc(rb[0].first_name)}</b>: ${esc(rb[0].manager)}, ${games}.`
      : `<b>Not Great Bob:</b> ${rb.map((r) => esc(r.manager)).join(", ")}, ${games} each.`));
  }
  if ((aw.mantle || []).length) {
    const n = aw.mantle[0].badges;
    const tied = aw.mantle.length > 1;
    awardItems.push(plain("Dust Off the Mantle", `${who(aw.mantle)}: ${n} ${n === 1 ? "badge" : "badges"}`
      + `${tied ? " each" : ""} on the trading card, ${tied ? "tied for " : ""}the most so far.`));
  }
  if ((aw.best_pickup || []).length) {
    const p = aw.best_pickup[0];
    awardItems.push(plain("Best Pickup", `<b>${esc(p.manager)}</b> (${esc(p.player)}): ${p.average.toFixed(2)} points a week over ${p.weeks} weeks since the pickup.`));
  }
  if ((aw.big_spender || []).length) {
    awardItems.push(plain("Big Spender", `${who(aw.big_spender)}: $${aw.big_spender[0].faab_spent} of free-agent budget spent, the most in the league.`));
  }
  if ((aw.steady || []).length) {
    const r = aw.steady[0];
    awardItems.push(plain("Steady as He Goes", `${who(aw.steady)}: the fewest moves, ${r.acquisitions} adds and ${r.trades} trades.`));
  }
  if (awardItems.length) {
    parts.push(sub("Mid-Season Recognition"));
    parts.push(plainList(awardItems));
  }

  // Second-half outlook
  const sh = hw.second_half;
  if (sh) {
    parts.push(sub("Second-Half Outlook"));
    const sos = sh.strength_of_schedule || [];
    if (sos.length) {
      // Remaining games vs the top / bottom N of the Week 7 power rankings.
      const n = sh.road_group_size, byName = Object.fromEntries(sos.map((r) => [r.manager, r]));
      const spots = (xs) => xs.map((x) => `#${x}`).join(", ");
      const headline = (names, key, group) => {
        const rows = names.map((m) => byName[m]);
        const k = rows[0][key].length, last = rows[0].games;
        return rows.length === 1
          ? `${esc(rows[0].manager)}: ${k} of the last ${last} against the ${group} ${n} in the Power Rankings (${spots(rows[0][key])})`
          : `${rows.map((r) => esc(r.manager)).join(" & ")}: ${k} of the last ${last} each against the ${group} ${n} in the Power Rankings`;
      };
      parts.push(note(
        `<b>Toughest road left:</b> ${headline(sh.toughest_road, "top", "top")}<br>`
        + `<b>Easiest road left:</b> ${headline(sh.easiest_road, "bottom", "bottom")}`));
    }
    const gameLine = (g) => `Week ${g.week}: #${g.away_rank} ${esc(g.away)} vs #${g.home_rank} ${esc(g.home)}`;
    parts.push(note(`<b>Top-${sh.top_last_rank} (as of Week ${hw.week}) showdowns still to come</b><br>`
      + (sh.top_games.length ? sh.top_games.map(gameLine).join("<br>") : "None left on the schedule.")));
    if (sh.teams >= sh.bottom_first_rank) {
      parts.push(note(`<b>Battles to avoid last (currently ranked ${sh.bottom_first_rank}-${sh.teams})</b><br>`
        + (sh.bottom_games.length ? sh.bottom_games.map(gameLine).join("<br>") : "None left on the schedule.")));
    }
  }

  body.innerHTML = parts.join("");
  body.querySelectorAll("[data-hw-pop]").forEach((el) => {
    el.addEventListener("click", () => openHalfwayModal(popups[el.dataset.hwPop]));
  });
  section.style.display = "";
  if (divider) divider.style.display = "";
}

// Popup for the Halfway Point's orange boxes. Reuses the streak modal
// shell (title badge + body), which already has its close wiring.
function openHalfwayModal(pop) {
  const modal = document.getElementById("streakModal");
  const badge = document.getElementById("streakModalBadge");
  const body = document.getElementById("streakModalBody");
  const closeBtn = document.getElementById("streakModalClose");
  if (!modal || !body || !pop) return;
  if (badge) badge.textContent = pop.title;
  body.innerHTML = pop.lines.map((l) => `<div class="streak-game-line"><span>${l}</span></div>`).join("");
  modal.classList.add("active");
  modal.setAttribute("aria-hidden", "false");
  document.body.style.overflow = "hidden";
  if (closeBtn) closeBtn.focus();
}

// "The Post-Season" (generate_recap.py / postseason.py): from the
// publication after Week 14 through the semifinals. Round 1: How We Got
// Here, Who's Who, the two quarterfinal previews and the bye note. Then the
// semifinal previews, then the championship. While it's showing, Game of
// the Week, Playoff Probability and the Playoff Paths sections are hidden.
function renderPostSeason(data) {
  const ps = data.postseason;
  const section = document.getElementById("postseason-section");
  const body = document.getElementById("postseason-body");
  if (!section || !body) return;
  if (!ps) {
    section.style.display = "none";
    return;
  }
  ["gotw-block", "playoff-prob-divider", "playoff-prob-section", "playoff-paths-divider",
   "playoff-paths-section", "bye-paths-divider", "bye-paths-section", "prime-time-divider",
   "prime-time-section"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.style.display = "none";
  });
  // Once the playoffs are underway, the regular-season-only sections go too.
  if (ps.phase !== "week14_done") {
    ["stat-divider", "stat-section", "standings-divider", "standings-section",
     "power-divider", "power-section", "power-criteria"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.style.display = "none";
    });
  }

  // Championship week: the Championship Game on top, then the semifinal
  // recaps, Highs and Lows (Ice Cold only, like every playoff week), then
  // the Record Books.
  if (ps.round === "Championship") {
    ["honorable-mention-wrap", "analytics-divider", "analytics-section",
     "halfway-divider", "halfway-section"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.style.display = "none";
    });
    document.getElementById("week-picker").after(section);
  }

  const esc = escapeHtml;
  const para = (txt) => (txt || "").split(/\n\s*\n/).map((p) => `<p class="recap-text">${esc(p.trim())}</p>`).join("");
  const missing = '<p class="load-state">Write-up not available.</p>';
  const sub = (title) => `<h4 class="hw-sub ps-sub">${esc(title)}</h4>`;
  const parts = [];

  document.getElementById("postseason-subtitle").textContent =
    { Quarterfinal: `${ps.season} Playoffs`, Semifinal: `${ps.season} Playoffs · Semifinals`,
      Championship: ps.subtitle || `${ps.season} Championship` }[ps.round] || "";
  document.getElementById("postseason-heading").textContent =
    ps.round === "Championship" ? "Championship Game" : "The Post-Season";

  // Centered "#1 Blake Pratt 10-4", with an optional italic line under it.
  const head = (rank, manager, record, tag) => `
    <div class="ps-team-head">
      <div class="ps-team-line"><span class="ps-seed">${esc(rank)}</span>
        <span class="ps-name">${esc(manager)}</span>${record ? ` <span class="ps-rec">${esc(record)}</span>` : ""}</div>
      ${tag ? `<div class="ps-tag">${esc(tag)}</div>` : ""}
    </div>`;
  if (Array.isArray(ps.teams) && ps.teams.length) {
    parts.push(sub("How We Got Here"));
    parts.push(ps.teams.map((t) => `<div class="ps-team">
      ${head(`#${t.story.seed}`, t.story.manager, t.story.record, t.story.label)}
      ${t.how_we_got_here ? para(t.how_we_got_here) : missing}</div>`).join(""));
    parts.push(sub("Playoff Profiles"));
    parts.push(ps.teams.map((t) => `<div class="ps-team">
      ${head(`#${t.story.seed}`, t.story.manager, t.story.record,
        t.career.first_playoff_appearance ? "Playoff debut"
          : `${ordinal(t.career.playoff_appearance_number)} playoffs`)}
      ${t.whos_who ? para(t.whos_who) : missing}</div>`).join(""));
  }

  if (Array.isArray(ps.missed) && ps.missed.length) {
    parts.push(sub("See You Next Year"));
    parts.push(ps.missed.map((t) => {
      const s = t.story;
      return `<div class="ps-team ps-missed">
        ${head(ordinal(s.final_rank), s.manager, s.record, s.last_place ? "Last place" : "")}
        ${t.see_you_next_year ? para(t.see_you_next_year) : missing}</div>`;
    }).join(""));
  }

  if ((ps.matchups || []).length) {
    if (ps.round !== "Championship") {
      parts.push(sub({ Quarterfinal: "Round 1 Matchups", Semifinal: "The Semifinals" }[ps.round] || ps.round));
    }
    if (ps.bye_text) parts.push(`<p class="recap-text hw-note ps-bye">${esc(ps.bye_text)}</p>`);
    parts.push(ps.matchups.map((m) => {
      const side = (s) => `#${s.seed} ${esc(s.manager)} <span class="ps-rec">(${esc(s.record)})</span>`;
      // Semifinals and final: higher seed on top, names stacked and centered between
      // mini versions of each manager's playoff card.
      const stacked = ps.round === "Semifinal" || ps.round === "Championship";
      if (stacked) {
        const [top, bottom] = [m.away, m.home].sort((x, y) => x.seed - y.seed);
        const slug = (n) => n.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
        const card = (s) => `<img class="ps-mini-card" alt="${esc(s.manager)} playoff card"
          src="images/cards/awards/playoffs-${ps.season}-${slug(s.manager)}-front.jpg"
          onerror="this.style.visibility='hidden'">`;
        m = Object.assign({}, m, { _head: `
          <div class="ps-matchup-head ps-head-cards">
            ${card(top)}
            <div class="ps-head-names">
              <div>${side(top)}</div>
              <div class="ps-vs ps-vs-line">vs</div>
              <div>${side(bottom)}</div>
            </div>
            ${card(bottom)}
          </div>` });
      }

      const chance = m.win_chance_from_season_scoring || {};
      const order = stacked
        ? [m.away, m.home].sort((x, y) => x.seed - y.seed).map((x) => x.manager)
        : Object.keys(chance);
      const odds = order.filter((k) => k in chance)
        .map((k) => `${esc(k.split(" ")[0])} ${chance[k]}%`).join(" · ");
      return `
        <div class="ps-matchup${ps.round === "Championship" ? " ps-final" : ""}">
          ${m._head || `<div class="ps-matchup-head">${side(m.away)} <span class="ps-vs">vs</span> ${side(m.home)}</div>`}
          ${odds ? `<div class="ps-odds">Win chance from season scoring: ${odds}</div>` : ""}
          <div class="ps-bar"></div>
          ${m.narrative ? para(m.narrative) : missing}
        </div>`;
    }).join(""));
  }

  body.innerHTML = parts.join("");
  section.style.display = "";
}

// Points Champion: the card (front only; it flips on Trading Cards) and the
// write-up, under the Impact Game once the regular season is over.
function renderPointsChampion(data) {
  const pc = data.points_champion;
  const section = document.getElementById("points-champ-section");
  if (!section) return;
  if (!pc || !pc.manager) {
    section.style.display = "none";
    return;
  }
  document.getElementById("points-champ-heading").textContent = `${pc.year} Points Champion`;
  document.getElementById("points-champ-subtitle").textContent =
    pc.team ? `${pc.manager} · ${pc.team}` : pc.manager;

  // Front only here; the card flips on the Trading Cards page.
  const img = document.getElementById("points-champ-img");
  const card = document.getElementById("points-champ-card");
  img.alt = `${pc.manager}, ${pc.year} Points Champion card`;
  img.onerror = () => { card.style.display = "none"; };
  img.src = `images/cards/awards/${pc.card_file}-front.jpg`;

  const text = document.getElementById("points-champ-text");
  text.innerHTML = pc.text
    ? pc.text.split(/\n\s*\n/).map((p) => `<p class="recap-text">${escapeHtml(p.trim())}</p>`).join("")
    : '<p class="load-state">Write-up not available.</p>';
  section.style.display = "";
}

function renderHonorableMention(recap) {
  const wrap = document.getElementById("honorable-mention-wrap");
  if (!wrap) return;

  const hasData = recap.honorable_mention_away_team && recap.honorable_mention_home_team
    && recap.honorable_mention_away_score != null && recap.honorable_mention_home_score != null;
  if (!hasData) {
    wrap.style.display = "none";
    return;
  }
  wrap.style.display = "";

  document.getElementById("hm-away-team").textContent = recap.honorable_mention_away_team;
  document.getElementById("hm-away-manager").textContent = recap.honorable_mention_away_manager || "";
  document.getElementById("hm-away-score").textContent = recap.honorable_mention_away_score;
  document.getElementById("hm-home-team").textContent = recap.honorable_mention_home_team;
  document.getElementById("hm-home-manager").textContent = recap.honorable_mention_home_manager || "";
  document.getElementById("hm-home-score").textContent = recap.honorable_mention_home_score;

  const card = document.getElementById("honorable-mention-card");
  card.onclick = () => openHonorableMentionModal(recap);
}

function openHonorableMentionModal(recap) {
  const modal = document.getElementById("honorableMentionModal");
  const body = document.getElementById("honorableMentionModalBody");
  const closeBtn = document.getElementById("honorableMentionModalClose");
  if (!modal || !body) return;

  body.textContent = recap.honorable_mention || "No write-up available yet.";

  modal.classList.add("active");
  modal.setAttribute("aria-hidden", "false");
  document.body.style.overflow = "hidden";
  if (closeBtn) closeBtn.focus();
}

function closeHonorableMentionModal() {
  const modal = document.getElementById("honorableMentionModal");
  if (!modal) return;
  modal.classList.remove("active");
  modal.setAttribute("aria-hidden", "true");
  document.body.style.overflow = "";
}

function openWeekInHistoryModal(wih) {
  const modal = document.getElementById("weekInHistoryModal");
  const body = document.getElementById("weekInHistoryModalBody");
  const closeBtn = document.getElementById("weekInHistoryModalClose");
  if (!modal || !body) return;

  body.textContent = wih.narrative || "No write-up available yet.";

  modal.classList.add("active");
  modal.setAttribute("aria-hidden", "false");
  document.body.style.overflow = "hidden";
  if (closeBtn) closeBtn.focus();
}

function closeWeekInHistoryModal() {
  const modal = document.getElementById("weekInHistoryModal");
  if (!modal) return;
  modal.classList.remove("active");
  modal.setAttribute("aria-hidden", "true");
  document.body.style.overflow = "";
}

function setupWeekInHistoryModal() {
  const overlay = document.getElementById("weekInHistoryModal");
  const closeBtn = document.getElementById("weekInHistoryModalClose");
  if (!overlay || !closeBtn) return;

  closeBtn.addEventListener("click", closeWeekInHistoryModal);
  overlay.addEventListener("click", (e) => {
    if (e.target === overlay) closeWeekInHistoryModal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && overlay.classList.contains("active")) closeWeekInHistoryModal();
  });
}

function setupHonorableMentionModal() {
  const overlay = document.getElementById("honorableMentionModal");
  const closeBtn = document.getElementById("honorableMentionModalClose");
  if (!overlay || !closeBtn) return;

  closeBtn.addEventListener("click", closeHonorableMentionModal);
  overlay.addEventListener("click", (e) => {
    if (e.target === overlay) closeHonorableMentionModal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && overlay.classList.contains("active")) closeHonorableMentionModal();
  });
}

function renderBoxScores(boxScores) {
  const grid = document.getElementById("box-score-grid");
  if (!grid) return;

  if (boxScores.length === 0) {
    grid.innerHTML = `<p class="load-state">No box scores yet.</p>`;
    return;
  }

  grid.innerHTML = boxScores.map((b, i) => `
    <div class="box-score-card" data-box-score-index="${i}">
      <div class="box-score-winner">${b.winner_team} <span class="box-score-score">${b.winner_score}</span></div>
      <div class="box-score-loser">${b.loser_team} <span class="box-score-score">${b.loser_score}</span></div>
    </div>
  `).join("");

  grid.querySelectorAll("[data-box-score-index]").forEach((card) => {
    card.addEventListener("click", () => {
      const b = boxScores[parseInt(card.dataset.boxScoreIndex, 10)];
      openBoxScoreModal(b);
    });
  });
}

function openBoxScoreModal(boxScore) {
  const modal = document.getElementById("boxScoreModal");
  const title = document.getElementById("boxScoreModalTitle");
  const body = document.getElementById("boxScoreModalBody");
  const closeBtn = document.getElementById("boxScoreModalClose");
  if (!modal || !title || !body) return;

  title.textContent = `${boxScore.winner_team} ${boxScore.winner_score} - ${boxScore.loser_score} ${boxScore.loser_team}`;
  body.textContent = boxScore.narrative || "No write-up for this game yet.";
  modal.classList.add("active");
  modal.setAttribute("aria-hidden", "false");
  document.body.style.overflow = "hidden";
  if (closeBtn) closeBtn.focus();
}

function closeBoxScoreModal() {
  const modal = document.getElementById("boxScoreModal");
  if (!modal) return;
  modal.classList.remove("active");
  modal.setAttribute("aria-hidden", "true");
  document.body.style.overflow = "";
}

function setupBoxScoreModal() {
  const overlay = document.getElementById("boxScoreModal");
  const closeBtn = document.getElementById("boxScoreModalClose");
  if (!overlay || !closeBtn) return;

  closeBtn.addEventListener("click", closeBoxScoreModal);
  overlay.addEventListener("click", (e) => {
    if (e.target === overlay) closeBoxScoreModal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && overlay.classList.contains("active")) closeBoxScoreModal();
  });
}

function renderCallouts(callouts, highestScoringPlayers, lowestScoringTeams) {
  const section = document.getElementById("callouts-section");
  const grid = document.getElementById("callout-grid");

  // Each entry carries a "kind" so the boxes (streaks, lowest team,
  // highest player) can share the Honorable Mention format and pick
  // their own popup. New records are covered by "Welcome to the Record
  // Books", not here.
  const entries = [];
  if (callouts.longest_win_streak) entries.push({ item: callouts.longest_win_streak, kind: "streak" });
  if (callouts.longest_loss_streak) entries.push({ item: callouts.longest_loss_streak, kind: "streak" });
  if (callouts.lowest_scoring_team) entries.push({ item: callouts.lowest_scoring_team, kind: "lowest" });
  if (callouts.highest_scoring_player) entries.push({ item: callouts.highest_scoring_player, kind: "highest" });

  if (entries.length === 0) {
    section.style.display = "none";
    return;
  }

  section.style.display = "";
  grid.innerHTML = entries.map((e) => renderCalloutHmCard(e.item, e.kind)).join("");

  equalizeCalloutHeights();
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(equalizeCalloutHeights);
  }

  const hasWeeklyScorers = highestScoringPlayers && Array.isArray(highestScoringPlayers.weeks)
    && highestScoringPlayers.weeks.length > 0;
  const hasWeeklyLowest = lowestScoringTeams && Array.isArray(lowestScoringTeams.weeks)
    && lowestScoringTeams.weeks.length > 0;

  Array.from(grid.children).forEach((el, i) => {
    const { item, kind } = entries[i];
    let onClick = null;
    if (kind === "streak" && item.streak_details) {
      onClick = () => openStreakModal(item);
    } else if (kind === "highest" && hasWeeklyScorers) {
      onClick = () => openHighestScoringPlayerModal(highestScoringPlayers);
    } else if (kind === "lowest" && hasWeeklyLowest) {
      onClick = () => openLowestScoringTeamModal(lowestScoringTeams);
    }
    if (onClick) {
      el.classList.add(el.classList.contains("callout-hm") ? "callout-hm-clickable" : "callout-clickable");
      el.addEventListener("click", onClick);
    }
  });
}

// Deep Dive — its own section, holding the "This Week in Club History"
// box, moved out of the Highs and Lows grid. Hidden when there's nothing
// to show.
function renderAnalyticsDeepDive(weekInHistory) {
  const divider = document.getElementById("analytics-divider");
  const section = document.getElementById("analytics-section");
  const grid = document.getElementById("analytics-grid");
  if (!section || !grid) return;

  const entries = [];
  if (weekInHistory) entries.push({ item: weekInHistoryToCalloutItem(weekInHistory), raw: weekInHistory, kind: "history" });

  if (entries.length === 0) {
    section.style.display = "none";
    if (divider) divider.style.display = "none";
    grid.innerHTML = "";
    return;
  }

  section.style.display = "";
  if (divider) divider.style.display = "";

  grid.innerHTML = entries.map((e) => renderCalloutHmCard(e.item, e.kind)).join("");

  // Wire clicks directly to each box by kind (order-matched against
  // entries; simpler and more robust than matching on rendered text).
  const boxes = Array.from(grid.querySelectorAll(".callout-hm"));
  entries.forEach((e, i) => {
    const el = boxes[i];
    if (!el) return;
    if (e.kind === "history" && e.raw.narrative) {
      el.classList.add("callout-hm-clickable");
      el.addEventListener("click", () => openWeekInHistoryModal(e.raw));
    }
  });
}

// Builds the compact callout-box display fields for "This Week in Club
// History" from the raw selected-game object ingest_csv.py wrote to
// stats.json — same {label, headline, subtitle, value} shape every other
// Honorable Mention-style box uses, so renderCalloutHmCard needs no
// history-specific rendering code of its own.
function weekInHistoryToCalloutItem(wih) {
  const winnerScore = wih.tie ? wih.away_score : (wih.winner === wih.away_manager ? wih.away_score : wih.home_score);
  const loserScore = wih.tie ? wih.home_score : (wih.winner === wih.away_manager ? wih.home_score : wih.away_score);
  return {
    label: "",
    headline: wih.tie
      ? `${wih.away_manager} tied ${wih.home_manager}`
      : `${wih.winner} def. ${wih.loser}`,
    subtitle: `${wih.year} \u00b7 Week ${wih.week}`,
    value: `${winnerScore} - ${loserScore}`,
  };
}

// Honorable Mention-style callout box: centered eyebrow label, name,
// optional italic subtitle, big number. Display wording is adjusted
// here (not in the generator) so the live page's data stays untouched.
function activeLabel(label) {
  return String(label || "").replace(/\bCurrent\b/g, "Active");
}

function renderCalloutHmCard(item, kind) {
  const valueDisplay = typeof item.value === "number"
    ? (Number.isInteger(item.value) ? item.value : item.value.toFixed(2))
    : item.value;

  let label = item.label;
  let headline = item.headline;
  let subtitle = item.subtitle || "";

  if (kind === "streak") {
    label = activeLabel(item.label);
    // Ties stack on separate lines instead of "A, B".
    const names = Array.isArray(item.streak_details) && item.streak_details.length
      ? item.streak_details.map((e) => e.manager)
      : String(item.headline).split(", ");
    headline = names.join("<br>");
  } else if (kind === "highest") {
    label = "Superstar";
    headline = item.headline;
    subtitle = "highest scoring player";
  }

  return `
    <div class="callout-hm">
      ${label ? `<span class="box-score-eyebrow">${label}</span>` : ""}
      <div class="callout-hm-headline">${headline}</div>
      ${subtitle ? `<div class="callout-hm-subtitle">${subtitle}</div>` : ""}
      <div class="callout-hm-value">${valueDisplay}</div>
    </div>
  `;
}

// Every Honorable Mention-style box takes the height of the tallest one.
function equalizeCalloutHeights() {
  const cards = Array.from(document.querySelectorAll("#callout-grid .callout-hm"));
  if (cards.length === 0) return;
  cards.forEach((c) => { c.style.minHeight = ""; });
  const tallest = Math.max(...cards.map((c) => c.getBoundingClientRect().height));
  cards.forEach((c) => { c.style.minHeight = `${Math.ceil(tallest)}px`; });
}

window.addEventListener("resize", equalizeCalloutHeights);

// "Welcome to the Record Books" — plain narrative sentences, one per
// achievement, non-clickable and centered (matching the tone of the
// "last week's pick" callout elsewhere on this page rather than a
// table or card). Entries are grouped first by category, then by the
// exact stat value within that category — two managers who hit the
// SAME mark (e.g. tied game scores) become one "share the record"
// sentence together; two managers in the same category at different
// values still get their own separate sentences.
const RECORD_BOOKS_LABELS = {
  top_avg: "Top 10 R/S Season Average",
  bottom_avg: "Bottom 10 R/S Season Average",
  top_game_score: "Top 15 R/S Game Score",
  bottom_game_score: "Bottom 15 R/S Game Score",
  top_playoff_score: "Top 5 Playoff Game Score",
  bottom_playoff_score: "Bottom 5 Playoff Game Score",
  top_win_streak: "Top 5 R/S Winning Streak",
  top_loss_streak: "Top 5 R/S Losing Streak",
  top_over100_streak: "Top 5 R/S Streak Over 100",
  top_under100_streak: "Top 5 R/S Streak Under 100",
  "25th_win": "25th Career Victory",
  "25th_loss": "25th Career Defeat",
};

// Display order, top to bottom: the Record Books page's order (the
// 125+ / sub-100 rate tables are never mentioned here).
const RECORD_BOOKS_ORDER = [
  "top_avg", "bottom_avg",
  "top_game_score", "bottom_game_score",
  "top_playoff_score", "bottom_playoff_score",
  "top_win_streak", "top_loss_streak",
  "top_over100_streak", "top_under100_streak",
  "25th_win", "25th_loss",
];

function ordinal(n) {
  const suffixes = ["th", "st", "nd", "rd"];
  const v = n % 100;
  return n + (suffixes[(v - 20) % 10] || suffixes[v] || suffixes[0]);
}

function fmtRecordNumber(v) {
  return typeof v === "number" ? (Number.isInteger(v) ? v : v.toFixed(2)) : v;
}

// Joins a list of already-HTML-safe name strings into natural
// English: "A", "A and B", or "A, B, and C".
function joinNames(names) {
  if (names.length === 1) return names[0];
  if (names.length === 2) return `${names[0]} and ${names[1]}`;
  return `${names.slice(0, -1).join(", ")}, and ${names[names.length - 1]}`;
}

// Builds the sentence for one tie-group: entries that share both a
// category (kind) and the exact same stat value. A group of one
// manager gets singular phrasing; two or more sharing the value get
// "share"/"tied for" phrasing instead.
function recordBooksSentence(kind, group) {
  const rank = ordinal(group[0].rank);
  const names = group.map((e) => `<b>${e.manager}</b>`);
  const value = group[0].value;
  const tied = group.length > 1;
  // A lone manager can still be tied with someone from an earlier
  // season — tied_count is how many rows on the full leaderboard share
  // this value, so anything beyond this group means "tied for the".
  const the = (group[0].tied_count || 1) > group.length ? "tied for the" : "the";

  switch (kind) {
    case "top_game_score":
      return tied
        ? `${joinNames(names)} share the ${rank}-highest R/S game score in league history — ${fmtRecordNumber(value)} points.`
        : `${names[0]}'s ${fmtRecordNumber(value)} points is ${the} ${rank}-highest R/S game score in league history.`;

    case "bottom_game_score":
      return tied
        ? `${joinNames(names)} share the ${rank}-lowest R/S game score in league history — ${fmtRecordNumber(value)} points.`
        : `${names[0]}'s ${fmtRecordNumber(value)} points is now ${the} ${rank}-lowest R/S game score in league history.`;

    case "top_win_streak":
      return tied
        ? `${joinNames(names)} are tied for the ${rank}-longest R/S winning streak in league history, each at ${value} games.`
        : `${names[0]}'s active winning streak has reached ${value} games — ${the} ${rank}-longest in league history.`;

    case "top_loss_streak":
      return tied
        ? `${joinNames(names)} are tied for the ${rank}-longest R/S losing streak in league history, each at ${value} games.`
        : `${names[0]}'s losing streak has reached ${value} games — ${the} ${rank}-longest in league history.`;

    case "top_avg":
      return tied
        ? `${joinNames(names)} both finished ${group[0].year} averaging ${fmtRecordNumber(value)} points — tied for the ${rank}-highest R/S season average in league history.`
        : `${names[0]} finished ${group[0].year} averaging ${fmtRecordNumber(value)} points — ${the} ${rank}-highest R/S season average in league history.`;

    case "bottom_avg":
      return tied
        ? `${joinNames(names)} both finished ${group[0].year} averaging ${fmtRecordNumber(value)} points — tied for the ${rank}-lowest R/S season average in league history.`
        : `${names[0]} finished ${group[0].year} averaging ${fmtRecordNumber(value)} points — ${the} ${rank}-lowest R/S season average in league history.`;

    case "top_playoff_score":
      return tied
        ? `${joinNames(names)} share the ${rank}-highest playoff score in league history — ${fmtRecordNumber(value)} points.`
        : `${names[0]}'s ${fmtRecordNumber(value)} points is ${the} ${rank}-highest playoff score in league history.`;

    case "bottom_playoff_score":
      return tied
        ? `${joinNames(names)} share the ${rank}-lowest playoff score in league history — ${fmtRecordNumber(value)} points.`
        : `${names[0]}'s ${fmtRecordNumber(value)} points is ${the} ${rank}-lowest playoff score in league history.`;

    case "top_over100_streak":
      return tied
        ? `${joinNames(names)} are tied for the ${rank}-longest streak of 100-point games in league history, each at ${value} games.`
        : `${names[0]}'s active streak of 100-point games has reached ${value} — ${the} ${rank}-longest in league history.`;

    case "top_under100_streak":
      return tied
        ? `${joinNames(names)} are tied for the ${rank}-longest streak of sub-100 games in league history, each at ${value} games.`
        : `${names[0]}'s streak of sub-100 games has reached ${value} — ${the} ${rank}-longest in league history.`;

    case "25th_win":
      return tied
        ? `${joinNames(names)} both just reached their 25th career win, tied for the ${rank}-fastest anyone has ever gotten there.`
        : `${names[0]} just picked up their 25th career win — ${the} ${rank}-fastest anyone has ever reached that mark.`;

    case "25th_loss":
      return tied
        ? `${joinNames(names)} both just picked up their 25th career loss, tied for the ${rank}-fastest anyone has ever gotten there.`
        : `${names[0]} just picked up their 25th career loss — ${the} ${rank}-fastest anyone has ever reached that mark.`;

    default:
      return "";
  }
}

function renderRecordBooks(data) {
  const divider = document.getElementById("record-books-divider");
  const section = document.getElementById("record-books-section");
  const wrap = document.getElementById("record-books-grid");
  if (!section || !wrap) return;

  const entries = data.weekly_recap?.record_books_entries || [];
  if (entries.length === 0) {
    section.style.display = "none";
    if (divider) divider.style.display = "none";
    wrap.innerHTML = "";
    return;
  }

  const byKind = {};
  entries.forEach((e) => {
    (byKind[e.kind] = byKind[e.kind] || []).push(e);
  });

  // One label per kind, not per entry — every sentence for the same
  // record type (e.g. multiple different ranks in "Top 15 R/S Game
  // Score") is grouped under a single header instead of repeating it.
  const kindGroups = [];
  RECORD_BOOKS_ORDER.forEach((kind) => {
    const kindEntries = byKind[kind];
    if (!kindEntries) return;

    const byValue = {};
    kindEntries.forEach((e) => {
      (byValue[String(e.value)] = byValue[String(e.value)] || []).push(e);
    });

    const sentences = Object.values(byValue)
      .sort((a, b) => a[0].rank - b[0].rank)
      .map((group) => recordBooksSentence(kind, group));

    kindGroups.push({ kind, sentences });
  });

  wrap.innerHTML = kindGroups.map((kg) => `
    <div class="sentence-item">
      <span class="sentence-label sentence-label-lg">${RECORD_BOOKS_LABELS[kg.kind]}</span>
      ${kg.sentences.map((s) => `<p class="sentence-text">${s}</p>`).join("")}
    </div>
  `).join("");

  section.style.display = "";
  if (divider) divider.style.display = "";
}

function openStreakModal(item) {
  const modal = document.getElementById("streakModal");
  const badge = document.getElementById("streakModalBadge");
  const body = document.getElementById("streakModalBody");
  const closeBtn = document.getElementById("streakModalClose");
  if (!modal || !body) return;

  // Header once, then one block per manager: name, then their games.
  if (badge) badge.textContent = activeLabel(item.label);
  body.innerHTML = item.streak_details.map((entry) => {
    const gamesList = entry.games.map((g) => `
      <div class="streak-game-line">
        <span>vs ${g.opponent}: ${g.manager_score} - ${g.opponent_score}</span>
        <span class="streak-game-yearweek">(${g.year}, W${g.week})</span>
      </div>`).join("");
    return `
      <div class="streak-modal-block">
        <div class="modal-name">${entry.manager}</div>
        <div class="streak-modal-body">${gamesList}</div>
      </div>`;
  }).join("");

  modal.classList.add("active");
  modal.setAttribute("aria-hidden", "false");
  document.body.style.overflow = "hidden";
  if (closeBtn) closeBtn.focus();
}

function closeStreakModal() {
  const modal = document.getElementById("streakModal");
  if (!modal) return;
  modal.classList.remove("active");
  modal.setAttribute("aria-hidden", "true");
  document.body.style.overflow = "";
}

function setupStreakModal() {
  const overlay = document.getElementById("streakModal");
  const closeBtn = document.getElementById("streakModalClose");
  if (!overlay || !closeBtn) return;

  closeBtn.addEventListener("click", closeStreakModal);
  overlay.addEventListener("click", (e) => {
    if (e.target === overlay) closeStreakModal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && overlay.classList.contains("active")) closeStreakModal();
  });
}

function openHighestScoringPlayerModal(highestScoringPlayers) {
  const modal = document.getElementById("highestScoringPlayerModal");
  const body = document.getElementById("highestScoringPlayerModalBody");
  const closeBtn = document.getElementById("highestScoringPlayerModalClose");
  if (!modal || !body) return;

  const rows = (highestScoringPlayers.weeks || []).slice().sort((a, b) => a.week - b.week);

  body.innerHTML = `
    <table class="record-table highest-scoring-table">
      <thead>
        <tr>
          <th>Week</th>
          <th class="col-name">Manager</th>
          <th class="col-name">Player</th>
          <th>Points</th>
        </tr>
      </thead>
      <tbody>
        ${rows.map((r) => `
          <tr>
            <td>${r.week}</td>
            <td class="col-name">${r.manager}</td>
            <td class="col-name">${r.player}</td>
            <td>${r.points}</td>
          </tr>
        `).join("")}
      </tbody>
    </table>
  `;

  modal.classList.add("active");
  modal.setAttribute("aria-hidden", "false");
  document.body.style.overflow = "hidden";
  if (closeBtn) closeBtn.focus();
}

function closeHighestScoringPlayerModal() {
  const modal = document.getElementById("highestScoringPlayerModal");
  if (!modal) return;
  modal.classList.remove("active");
  modal.setAttribute("aria-hidden", "true");
  document.body.style.overflow = "";
}

function setupHighestScoringPlayerModal() {
  const overlay = document.getElementById("highestScoringPlayerModal");
  const closeBtn = document.getElementById("highestScoringPlayerModalClose");
  if (!overlay || !closeBtn) return;

  closeBtn.addEventListener("click", closeHighestScoringPlayerModal);
  overlay.addEventListener("click", (e) => {
    if (e.target === overlay) closeHighestScoringPlayerModal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && overlay.classList.contains("active")) closeHighestScoringPlayerModal();
  });
}

function openLowestScoringTeamModal(lowestScoringTeams) {
  const modal = document.getElementById("lowestScoringTeamModal");
  const body = document.getElementById("lowestScoringTeamModalBody");
  const closeBtn = document.getElementById("lowestScoringTeamModalClose");
  if (!modal || !body) return;

  const rows = (lowestScoringTeams.weeks || []).slice().sort((a, b) => a.week - b.week);

  body.innerHTML = `
    <table class="record-table lowest-scoring-table">
      <thead>
        <tr>
          <th>Week</th>
          <th class="col-name">Manager</th>
          <th>Score</th>
        </tr>
      </thead>
      <tbody>
        ${rows.map((r) => `
          <tr>
            <td>${r.week}</td>
            <td class="col-name">${r.manager}</td>
            <td>${r.score}</td>
          </tr>
        `).join("")}
      </tbody>
    </table>
  `;

  modal.classList.add("active");
  modal.setAttribute("aria-hidden", "false");
  document.body.style.overflow = "hidden";
  if (closeBtn) closeBtn.focus();
}

function closeLowestScoringTeamModal() {
  const modal = document.getElementById("lowestScoringTeamModal");
  if (!modal) return;
  modal.classList.remove("active");
  modal.setAttribute("aria-hidden", "true");
  document.body.style.overflow = "";
}

function setupLowestScoringTeamModal() {
  const overlay = document.getElementById("lowestScoringTeamModal");
  const closeBtn = document.getElementById("lowestScoringTeamModalClose");
  if (!overlay || !closeBtn) return;

  closeBtn.addEventListener("click", closeLowestScoringTeamModal);
  overlay.addEventListener("click", (e) => {
    if (e.target === overlay) closeLowestScoringTeamModal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && overlay.classList.contains("active")) closeLowestScoringTeamModal();
  });
}

function renderStreaks(data) {
  const wrap = document.getElementById("streaks-wrap");
  const cs = data.current_streaks;
  if (!cs) {
    wrap.innerHTML = `<p class="load-state">No streak data found yet.</p>`;
    return;
  }

  function streakTable(title, rows, key) {
    if (!rows || rows.length === 0) {
      return `<div class="record-section"><h3>${title}</h3><p class="load-state">No active streaks.</p></div>`;
    }
    const body = rows.map((row) => `
      <tr>
        <td class="col-name">${row.manager}</td>
        <td>${row[key]} games</td>
      </tr>
    `).join("");
    return `
      <div class="record-section">
        <h3>${title}</h3>
        <table class="record-table streak-table">
          <thead><tr><th class="col-name">Manager</th><th>Streak</th></tr></thead>
          <tbody>${body}</tbody>
        </table>
      </div>
    `;
  }

  const winTable = streakTable("Winning Streak Leaders", cs.top_current_winning_streaks, "win_streak");
  const loseTable = streakTable("Losing Streak Leaders", cs.top_current_losing_streaks, "loss_streak");

  wrap.innerHTML = `<div class="record-row">${winTable}${loseTable}</div>`;
}

// "Playoff Paths" and "Path to a Bye" (from ingest_csv.py
// compute_playoff_paths / playoff_paths.py): one row per team still alive,
// tap to see what it needs. Shown after Weeks 11-13 (bye after 12-13).
function renderPlayoffPaths(data) {
  const pp = data.playoff_paths;
  const show = (prefix, teams, goal) => {
    const divider = document.getElementById(`${prefix}-divider`);
    const section = document.getElementById(`${prefix}-section`);
    const wrap = document.getElementById(`${prefix}-wrap`);
    const meta = document.getElementById(`${prefix}-meta`);
    if (!section || !wrap) return;
    if (!pp || !Array.isArray(teams) || !teams.length) {
      section.style.display = "none";
      if (divider) divider.style.display = "none";
      return;
    }
    const left = 14 - pp.week;
    meta.textContent = `After Week ${pp.week}: what every team still in the running needs to ${goal}, `
      + `from every possible result of the last ${left} week${left === 1 ? "" : "s"}. `
      + "Ties go to head-to-head among the tied teams, then total points. Tap a team.";
    const pct = (x) => (x > 0 && x < 0.01 ? "under 1%" : `${Math.round(x * 100)}%`);
    const pill = {
      clinched: ["pp-pill pp-clinched", "Clinched"],
      alive: ["pp-pill", "Alive"],
      points_only: ["pp-pill pp-points", "Points tiebreaker only"],
    };
    wrap.innerHTML = teams.map((t) => {
      const [cls, label] = pill[t.status] || pill.alive;
      const kg = t.key_game;
      const keyHtml = kg && t.status !== "clinched"
        ? `<div class="pp-key"><span>Key game</span>Wk ${kg.week} vs ${escapeHtml(kg.opponent)}`
          + (kg.also && kg.also.length ? ` (${escapeHtml(kg.also.join(", "))} just as big)` : "")
          + `. Win it: in without a tiebreaker in ${pct(kg.win_in)} of scenarios. Lose it: ${pct(kg.lose_in)}.</div>`
        : "";
      // Who to root for in the coming week's other games, biggest swing first.
      const cheer = t.cheering && t.cheering.length && t.status !== "clinched"
        ? `<div class="pp-key pp-cheer"><span>Cheering for this week</span>`
          + t.cheering.map((c) => `${escapeHtml(c.for)} (over ${escapeHtml(c.against)})`).join(" · ")
          + `</div>`
        : "";
      // Last week only: under each line that can end in a points tie, who
      // to outscore (ahead on points now) and who not to get outscored by.
      const num = (x) => x.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
      const tieBlock = (tb) => {
        if (!tb) return "";
        const h2h = tb.head_to_head || [];
        const outscore = tb.outscore || [];
        const holdOff = tb.hold_off || [];
        if (!h2h.length && !outscore.length && !holdOff.length) return "";
        const names = (xs) => xs.length > 1 ? xs.slice(0, -1).join(", ") + " & " + xs[xs.length - 1] : xs[0];
        const list = (rows) => `<ul class="pp-tb-list">${rows.map((r) =>
          `<li>${escapeHtml(r.manager)} by more than ${num(r.by)} points</li>`).join("")}</ul>`;
        let html = `<div class="pp-tb"><span>Tiebreaker scenarios</span>`;
        if (h2h.length) {
          html += `<div class="pp-tb-head">Head-to-head settles it:</div><ul class="pp-tb-list">`
            + h2h.map((x) => `<li>Tied with ${escapeHtml(names(x.tied_with))}`
              + (x.spots > 1 ? ` for ${x.spots} spots` : "") + `: `
              + (x.wins ? '<span class="pp-yes">you win it</span>' : '<span class="pp-no">you lose it</span>') + `</li>`).join("")
            + `</ul>`;
        }
        if (outscore.length || holdOff.length) {
          html += `<div class="pp-tb-head">Comes down to points</div>`
            + `<div class="pp-tb-note">Against whichever of these you end up tied with:</div>`
            + (outscore.length ? `<div class="pp-tb-sub">Outscore:</div>${list(outscore)}` : "")
            + (holdOff.length ? `<div class="pp-tb-sub">${outscore.length ? "And don't" : "Don't"} get outscored by:</div>${list(holdOff)}` : "");
        }
        return html + `</div>`;
      };
      const word = (txt) => escapeHtml(txt)
        .replace("CLINCHED.", '<span class="pp-yes">CLINCHED.</span>')
        .replace("ELIMINATED.", '<span class="pp-no">ELIMINATED.</span>');
      const lines = t.lines.map((l) => `<li><b>${escapeHtml(l.when)}:</b> ${word(l.text)}${tieBlock(l.tiebreak)}</li>`).join("");
      // Last week: the short version up top, every scenario folded away.
      const sm = t.summary;
      const short = sm
        ? `<div class="pp-path"><span>Easiest path</span>${sm.easiest ? escapeHtml(sm.easiest) : "None without a tiebreaker."}</div>`
          + (sm.hardest ? `<div class="pp-path pp-path-hard"><span>Hardest path</span>${escapeHtml(sm.hardest)}</div>` : "")
          + (sm.if_lose ? `<div class="pp-path pp-path-lose"><span>If you lose</span>${escapeHtml(sm.if_lose)}</div>` : "")
        : "";
      const linesHtml = sm
        ? `<details class="pp-all"><summary>Every scenario</summary><ul class="pp-lines">${lines}</ul></details>`
        : `<ul class="pp-lines">${lines}</ul>`;
      return `
        <details class="pp-team">
          <summary>
            <span class="pp-rank">${t.rank}</span>
            <span class="pp-name">${escapeHtml(t.manager)}</span>
            <span class="pp-rec">${escapeHtml(t.record)}</span>
            <span class="${cls}">${label}</span>
          </summary>
          <div class="pp-body">
            <div class="pp-left">Left: ${t.remaining.map((r) => `Wk ${r.week} ${escapeHtml(r.opponent)}`).join(" · ")}</div>
            ${sm ? "" : keyHtml}
            ${short}
            ${cheer}
            ${t.status === "clinched" ? `<ul class="pp-lines">${lines}</ul>` : linesHtml}
          </div>
        </details>`;
    }).join("");
    section.style.display = "";
    if (divider) divider.style.display = "";
  };
  show("playoff-paths", pp && pp.playoffs, `make the top ${pp ? pp.playoff_spots : 6}`);
  show("bye-paths", pp && pp.bye, "finish 1st or 2nd");
}

function renderPlayoffProbability(data) {
  const section = document.getElementById("playoff-prob-wrap").closest(".record-section");
  const meta = document.getElementById("playoff-prob-meta");
  const wrap = document.getElementById("playoff-prob-wrap");
  const divider = section.previousElementSibling; // the <hr> right before this section

  const pp = data.playoff_probabilities;

  if (!pp || !pp.visible) {
    // Season not far enough along, or already fully decided — hide
    // the whole section (and its leading divider) rather than show
    // an empty box.
    if (pp && pp.reason === "too_early") {
      section.style.display = "";
      if (divider) divider.style.display = "";
      meta.textContent = "";
      wrap.innerHTML = `<p class="load-state">Coming after Week 3.</p>`;
    } else {
      section.style.display = "none";
      if (divider) divider.style.display = "none";
    }
    return;
  }

  section.style.display = "";
  if (divider) divider.style.display = "";
  const seasonCount = data.playoff_probability_model?.seasons_used?.length || 0;
  const hist = `${seasonCount} historical season${seasonCount === 1 ? "" : "s"}`;
  meta.textContent = pp.sim_weight
    ? `Through Week ${pp.current_week}: ${Number(pp.sim_runs || 0).toLocaleString()} simulations of the rest of the season on the real remaining schedule, blended with ${hist}.`
    : `Based on ${hist} through Week ${pp.current_week}, adjusted for points scored and Luck Factor.`;

  const rows = pp.managers; // already sorted by probability descending

  const body = rows.map((row) => `
    <tr>
      <td class="col-name">${row.manager}</td>
      <td>${row.wins}-${row.losses}</td>
      <td class="msi-score">${row.clinched ? "<strong>Clinched</strong>" : (row.eliminated ? "Eliminated" : `${row.probability}%`)}</td>
      <td class="num col-extra">${row.points_scored.toFixed(1)}</td>
      <td class="num col-extra">${row.schedule_difficulty >= 0 ? "+" : ""}${(row.schedule_difficulty * 100).toFixed(1)}%</td>
    </tr>
  `).join("");

  wrap.innerHTML = `
    <table class="msi-table">
      <thead>
        <tr>
          <th class="col-name">Manager</th>
          <th>Record</th>
          <th class="col-msi">Probability</th>
          <th class="num col-extra">Points</th>
          <th class="num col-extra">Luck Factor</th>
        </tr>
      </thead>
      <tbody>${body}</tbody>
    </table>
  `;
}

function renderPowerRankings(data) {
  const wrap = document.getElementById("power-wrap");
  const pr = data.power_rankings;
  if (!pr || !pr.rankings || pr.rankings.length === 0) {
    wrap.innerHTML = `<p class="load-state">No power rankings data found yet.</p>`;
    return;
  }

  const rows = pr.rankings; // already sorted by power_score descending

  // Competition-style ranks (1, 1, 3). The table leaves tied rows
  // blank; the modal shows the shared number.
  const ranks = [];
  const sharedRanks = [];
  let lastValue = null;
  rows.forEach((row, i) => {
    if (lastValue !== null && row.power_score === lastValue) {
      ranks.push("");
      sharedRanks.push(sharedRanks[i - 1]);
    } else {
      ranks.push(String(i + 1));
      sharedRanks.push(i + 1);
      lastValue = row.power_score;
    }
  });
  const boldRows = new Set([0]);
  for (let i = 1; i < ranks.length; i++) {
    if (ranks[i] === "") boldRows.add(i);
    else break;
  }

  const fmtPct = (v) => (v * 100).toFixed(1) + "%";
  const fmtDiff = (v) => (v >= 0 ? "+" : "") + (v * 100).toFixed(1) + "%";

  let html = `
    <table class="msi-table">
      <thead>
        <tr>
          <th class="col-rank">Rank</th>
          <th class="col-name">Manager</th>
          <th class="col-msi">Tot Points</th>
          <th class="num col-extra">Win %</th>
          <th class="num col-extra">Scoring</th>
          <th class="num col-extra">Luck Factor</th>
        </tr>
      </thead>
      <tbody>
  `;

  rows.forEach((row, i) => {
    html += `
        <tr class="${boldRows.has(i) ? "rank-first" : ""}">
          <td class="rank-cell col-rank">${ranks[i]}</td>
          <td class="col-name msi-name-cell" tabindex="0" role="button" aria-haspopup="dialog">${row.manager}</td>
          <td class="msi-score col-msi">${row.power_score}</td>
          <td class="num col-extra">${row.win_pct_points}</td>
          <td class="num col-extra">${row.points_scored_points}</td>
          <td class="num col-extra">${row.schedule_difficulty_points}</td>
        </tr>
    `;
  });

  html += `</tbody></table>`;
  wrap.innerHTML = html;

  setupModal(rows, sharedRanks, fmtPct, fmtDiff);
}

function setupModal(rows, sharedRanks, fmtPct, fmtDiff) {
  const overlay = document.getElementById("statModal");
  const closeBtn = document.getElementById("modalClose");
  let lastFocused = null;

  function openModal(rank, m) {
    document.getElementById("modalMgrName").textContent = m.manager;
    document.getElementById("modalMgrRank").textContent = `Rank #${rank}`;
    document.getElementById("modalWinPct").textContent = fmtPct(m.win_pct);
    document.getElementById("modalWinPctPts").textContent = m.win_pct_points;
    document.getElementById("modalPtsScored").textContent = m.points_scored.toFixed(2);
    document.getElementById("modalPtsScoredPts").textContent = m.points_scored_points;
    document.getElementById("modalSchedDiff").textContent = fmtDiff(m.schedule_difficulty);
    document.getElementById("modalSchedPts").textContent = m.schedule_difficulty_points;
    document.getElementById("modalPowerScore").textContent = m.power_score;
    lastFocused = document.activeElement;
    overlay.classList.add("active");
    overlay.setAttribute("aria-hidden", "false");
    closeBtn.focus();
    document.body.style.overflow = "hidden";
  }

  function closeModal() {
    overlay.classList.remove("active");
    overlay.setAttribute("aria-hidden", "true");
    document.body.style.overflow = "";
    if (lastFocused) lastFocused.focus();
  }

  document.querySelectorAll(".msi-name-cell").forEach((cell, i) => {
    const openThis = () => openModal(sharedRanks[i], rows[i]);
    cell.addEventListener("click", openThis);
    cell.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        openThis();
      }
    });
  });

  closeBtn.addEventListener("click", closeModal);
  overlay.addEventListener("click", (e) => {
    if (e.target === overlay) closeModal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && overlay.classList.contains("active")) closeModal();
  });
}

function renderStandings(data) {
  const wrap = document.getElementById("standings-wrap");
  const st = data.current_standings;
  if (!st || !st.standings || st.standings.length === 0) {
    wrap.innerHTML = `<p class="load-state">No standings data found yet.</p>`;
    return;
  }

  const rows = st.standings; // already sorted with H2H/points tiebreak applied

  const body = rows.map((row) => {
    const record = row.ties > 0 ? `${row.wins}-${row.losses}-${row.ties}` : `${row.wins}-${row.losses}`;
    return `
      <tr>
        <td class="col-name">${row.manager}</td>
        <td class="col-name">${row.team_name}</td>
        <td>${record}</td>
        <td>${row.points_for.toFixed(2)}</td>
        <td>${row.points_against.toFixed(2)}</td>
      </tr>
    `;
  }).join("");

  wrap.innerHTML = `
    <table class="record-table standings-table">
      <thead>
        <tr>
          <th class="col-name">Manager</th>
          <th class="col-name">Team Name</th>
          <th>Record</th>
          <th>Points For</th>
          <th>Points Against</th>
        </tr>
      </thead>
      <tbody>${body}</tbody>
    </table>
  `;
}
