#!/usr/bin/env node
/* Tests for the stream-timeline SVG. Needs node, which the app itself does not:
 * the chart is pure arithmetic over sampled points, and it fails quietly — a
 * divide-by-zero draws an empty box rather than throwing.
 *
 *     node scripts/test_history_svg.js [path/to/app.js]
 */
const fs = require("fs");
const target =
  process.argv[2] || require("path").join(__dirname, "..", "rumble_rank", "web", "app.js");
const src = fs.readFileSync(target, "utf8");
const loc = { hostname: "127.0.0.1", protocol: "http:" };
const g = { location: loc };
new Function("window", "location", src)(g, loc);
const {
  historySvg, historyModel, nearestIndex, axisTicks, elapsedLabel, availableMetrics,
  logTicks, logBound, categorySwitches, historyCaption, historyExportUrl,
  primarySlugFromPoints, recordingLabel, seriesIsLive, maybeStillLive, recordingUrl,
  wentLiveAt, climateCaption, climateBarsHtml, CLIMATE_METRICS,
  filterRecordings, pageOf, recordingHaystack,
  sortRecordings, recordingChannels, recordingChannelKey,
} = g.RumbleRank;

let fails = 0;
const ok = (name, cond, extra) => {
  console.log(`${cond ? "ok  " : "FAIL"} ${name}${cond || extra === undefined ? "" : "  -> " + JSON.stringify(extra)}`);
  if (!cond) fails++;
};

const T = 1787436128;
// Shaped like what the server actually stores: a sparse ranked point, then
// viewer/chat samples every 30s.
const real = [
  { t: T, v: 1780, r: 1, n: 1200, l: 40 },
  { t: T + 27, v: 1774, e: 1.69, c: 30, m: 15.17 },
  { t: T + 57, v: 1779, e: 1.97, c: 35, m: 15.76 },
  { t: T + 90, v: 1802, r: 2, n: 1205 },
];

const svg = historySvg(real);
ok("renders an svg", svg.includes("<svg") && svg.includes(`viewBox="0 0 ${historyModel(real).W} ${historyModel(real).H}"`), svg.slice(0, 80));
ok("draws the viewer line", (svg.match(/hs-line/g) || []).length === 2, svg.match(/hs-line/g));
ok("fills under it", svg.includes("hv-fill"));
ok("marks each rank point", (svg.match(/hs-dot/g) || []).length === 2, svg.match(/hs-dot/g));
ok("draws the sparse rank series dashed", svg.includes("hs-sparse"));
ok("one hover catcher over the plot", (svg.match(/hcatch/g) || []).length === 1);
ok("a guide and one marker per series to move", svg.includes("hguide") && (svg.match(/class="hmark"/g) || []).length === 2, svg.match(/class="hmark"/g));
ok("no native title tooltips left to double up", !svg.includes("<title>"));
ok("labels the best rank at the top", svg.includes("#1"));

// --- readable increments ----------------------------------------------------

ok("gridlines are labelled", (svg.match(/ha-metric ha-l/g) || []).length >= 4, svg.match(/ha-metric ha-l/g));
ok("time axis is labelled across", (svg.match(/class="hg hg-t"/g) || []).length === 5);
ok("steps land on round numbers", axisTicks(1802, 4).join(",") === "0,500,1000,1500,2000", axisTicks(1802, 4));
ok("...for small streams too", axisTicks(7, 4).join(",") === "0,2,4,6,8", axisTicks(7, 4));
ok("...and for a single viewer", axisTicks(1, 4).join(",") === "0,0.25,0.5,0.75,1", axisTicks(1, 4));
ok("the ceiling is a gridline, so the line never touches the top", (() => {
  const m = historyModel(real);
  const top = m.axisLabels.filter((l) => l.side === "left").map((l) => l.text);
  return top.indexOf("2,000") >= 0;
})(), historyModel(real).axisLabels.map((l) => l.text));
ok("no NaN coordinates", !/NaN/.test(svg));

// x positions must be monotonic across the viewer line
const pts = svg
  .match(/class="hs-line" style="stroke:#c6f04d" points="([^"]+)"/)[1]
  .split(" ")
  .map((p) => Number(p.split(",")[0]));
ok("time runs left to right", pts.every((x, i) => i === 0 || x >= pts[i - 1]), pts);

// rank is inverted: #1 must sit higher (smaller y) than #2
const dots = [...svg.matchAll(/hs-dot" style="fill:#7cc4ff" cx="([\d.]+)" cy="([\d.]+)"/g)].map(
  (m) => Number(m[2])
);
ok("#1 is drawn above #2", dots[0] < dots[1], dots);

// --- degenerate inputs ------------------------------------------------------

const flat = historySvg([
  { t: T, v: 0 },
  { t: T + 30, v: 0 },
]);
ok("all-zero viewers do not divide by zero", !/NaN|Infinity/.test(flat));

const noRank = historySvg([
  { t: T, v: 5 },
  { t: T + 30, v: 9 },
]);
ok("a series with no rank still draws", noRank.includes("hs-line") && !noRank.includes("hs-dot"));

const oneRank = historySvg([
  { t: T, v: 5, r: 3 },
  { t: T + 30, v: 9 },
]);
ok("a single rank point draws a dot but no line", oneRank.includes("hs-dot") && (oneRank.match(/hs-line/g) || []).length === 1);

const sameTime = historySvg([
  { t: T, v: 5 },
  { t: T, v: 9 },
]);
ok("two samples at the same instant do not divide by zero", !/NaN|Infinity/.test(sameTime));

const gappy = historySvg([
  { t: T, r: 4 },
  { t: T + 30, c: 3 },
  { t: T + 60, v: 12 },
]);
ok("points missing viewers are skipped, not zeroed", !/NaN/.test(gappy) && gappy.includes("hs-dot"));

// --- choosing what is drawn --------------------------------------------------

const rich = [
  { t: T, v: 1780, r: 1, n: 1200, c: 30, e: 1.69, m: 15.2, l: 40, cr: { news: 2 } },
  { t: T + 30, v: 1774, c: 33, e: 1.86, m: 15.8 },
  { t: T + 60, v: 1802, c: 35, e: 1.94, m: 16.1 },
  { t: T + 90, v: 1790, r: 2, n: 1205, c: 31, e: 1.73, m: 14.9, l: 41, cr: { news: 3 } },
];

const keys = availableMetrics(rich).map((m) => m.key);
ok("offers every metric the series carries", keys.join(",") === "v,r,c,e,m,l,cr:primary", keys);
ok("offers nothing the series lacks", availableMetrics([{ t: T, v: 1 }]).map((m) => m.key).join(",") === "v");

const three = historySvg(rich, null, ["v", "c", "e"]);
ok("draws one line per chosen metric", (three.match(/hs-line/g) || []).length === 3, three.match(/hs-line/g));
ok("leaves out what was not chosen", !three.includes("#7cc4ff"), "rank colour present");
ok("legend names the chosen metrics", three.includes("Chatters") && three.includes("Engagement"));
ok("legend says the shared side keeps separate scales", three.includes("each line keeps its own scale"));
// --- sides, and a number for every metric ------------------------------------

const mixed = historyModel(rich, ["v", "c", "r", "cr:primary"]);
ok("counts go left", mixed.lines.filter((l) => l.side === "left").map((l) => l.meta.key).join(",") === "v,c");
ok("ranks go right", mixed.lines.filter((l) => l.side === "right").map((l) => l.meta.key).join(",") === "r,cr:primary");
ok("every count gets its own coloured numbers",
   new Set(mixed.axisLabels.filter((l) => l.side === "left").map((l) => l.color)).size === 2,
   mixed.axisLabels.filter((l) => l.side === "left").map((l) => l.text + l.color));
ok("count numbers carry their series' colour",
   mixed.axisLabels.filter((l) => l.side === "left").every((l) => /^#[0-9a-f]{6}$/i.test(l.color)));
/* Ranks read against one shared axis, so its numbers belong to no single
 * series and are left uncoloured. */
ok("the rank axis is shared, not per-series",
   mixed.axisLabels.filter((l) => l.side === "right").every((l) => l.color === null),
   mixed.axisLabels.filter((l) => l.side === "right"));
ok("...and both rank series read off it",
   mixed.lines.filter((l) => l.side === "right").every((l) => l.shared && l.y === mixed.lines.find((x) => x.side === "right").y));
ok("a count sharing the left is not called solo",
   mixed.lines.filter((l) => l.side === "left").every((l) => !l.solo));

const soloBoth = historyModel(rich, ["v", "r"]);
ok("one per side keeps the full labelled axes", soloBoth.lines.every((l) => l.solo));

// A rank that never moved must not read as the best it could possibly be.
// Anchored, it is simply drawn where #4 belongs on a #1-and-down axis.
const stuckPoints = [{ t: T, r: 4 }, { t: T + 30, r: 4 }, { t: T + 60, r: 4 }];
const stuck = historyModel(stuckPoints, ["r"], null, { anchorTop: true });
ok("a flat rank is not pinned to the top", stuck.lines[0].y(4) > stuck.pad.t + 1, stuck.lines[0].y(4));
ok("...and the axis still starts at #1", stuck.axisLabels[0].text === "#1", stuck.axisLabels.map((l) => l.text));

// Unanchored there is no #1 to place it against, so centre it rather than
// park it at an edge that would read as best or worst possible.
const stuckFit = historyModel(stuckPoints, ["r"], null, { anchorTop: false });
ok("unanchored, a flat rank is centred",
   Math.abs(stuckFit.lines[0].y(4) - (stuckFit.pad.t + stuckFit.plotH / 2)) < 0.01,
   stuckFit.lines[0].y(4));
ok("...and still gets its number", stuckFit.axisLabels.map((l) => l.text).join(",") === "#4",
   stuckFit.axisLabels);

// The broad category line is named from the payload when it knows the label.
const named = historySvg(rich, null, ["cr:primary"], { news: "News" });
ok("the category line uses the label, not the slug", named.includes("News rank") && !named.includes("news rank"));
ok("...tidying the slug when unnamed", historySvg(rich, null, ["cr:primary"]).includes("News rank"));

// --- one line for the game, whichever game it is -----------------------------

const GAMES = { gaming: "Gaming", "sea-of-stars": "Sea of Stars", "atelier-ryza": "Atelier Ryza" };
const played = [
  { t: T, cr: { gaming: 5, "sea-of-stars": 2 }, cp: "gaming" },
  { t: T + 60, cr: { gaming: 4, "sea-of-stars": 1 }, cp: "gaming" },
  { t: T + 120, cr: { gaming: 4, "atelier-ryza": 3 }, cp: "gaming" },
  { t: T + 180, cr: { gaming: 3, "atelier-ryza": 2 }, cp: "gaming" },
];
const merged = availableMetrics(played, GAMES).map((m) => `${m.key}:${m.label}`);
ok("subcategories merge into one line",
   merged[0] === "cr:primary:Gaming rank" && merged[1] === "cr:sub:Subcategory rank", merged);
ok("...with the individual ones still offered underneath",
   merged.slice(2).join(",") === "cr:sea-of-stars:Sea of Stars rank,cr:atelier-ryza:Atelier Ryza rank",
   merged.slice(2));
ok("the individual lines are marked as detail",
   availableMetrics(played, GAMES).slice(2).every((m) => m.detail === true));

// Rumble files a genre and a game at the same level and swaps between them.
const mixedLevels = [
  { t: T, cr: { gaming: 6, "role-playing-games": 3 }, cp: "gaming" },
  { t: T + 60, cr: { gaming: 5, "sea-of-stars": 1 }, cp: "gaming" },
];
const levelLine = historyModel(mixedLevels, ["cr:sub"], { gaming: "Gaming" }).lines[0];
ok("a genre in the subcategory slot is kept, not dropped",
   levelLine.pts.map((p) => p.value).join(",") === "3,1", levelLine.pts);
ok("...and named for what it is",
   levelLine.pts.map((p) => p.note).join(",") === "Role Playing Games,Sea of Stars", levelLine.pts);
ok("the legend says what the line currently measures",
   historySvg(mixedLevels, null, ["cr:sub"], { gaming: "Gaming" }).includes("Subcategory rank · Sea of Stars"));

const gameLine = historyModel(played, ["cr:sub"], GAMES).lines[0];
ok("the subcategory line runs across both games", gameLine.pts.map((p) => p.value).join(",") === "2,1,3,2",
   gameLine.pts.map((p) => p.value));
ok("the broad category keeps its own line",
   historyModel(played, ["cr:primary"], GAMES).lines[0].pts.map((p) => p.value).join(",") === "5,4,4,3");

const ctx = g.RumbleRank.categoryContext(played, GAMES);
ok("the subcategory is named per point", ctx.subLabel(played[0]) === "Sea of Stars" && ctx.subLabel(played[3]) === "Atelier Ryza");
ok("a title keeps its small words down",
   g.RumbleRank.categoryContext([{ cr: { gaming: 1, "the-legend-of-zelda": 2 }, cp: "gaming" }], {})
     .subLabel({ cr: { gaming: 1, "the-legend-of-zelda": 2 }, cp: "gaming" }) === "The Legend of Zelda");
ok("each reading remembers its subcategory",
   historyModel(played, ["cr:sub"], GAMES).lines[0].pts.map((p) => p.note).join(",") ===
     "Sea of Stars,Sea of Stars,Atelier Ryza,Atelier Ryza",
   historyModel(played, ["cr:sub"], GAMES).lines[0].pts.map((p) => p.note));

// Histories recorded before cp existed still have to split correctly.
const legacy = played.map((p) => ({ t: p.t, cr: p.cr }));
const legacyCtx = g.RumbleRank.categoryContext(legacy, GAMES, "gaming");
ok("the stream's current primary rescues an old history",
   legacyCtx.primaryOf(legacy[2]) === "gaming" && legacyCtx.subOf(legacy[2]) === "atelier-ryza");
const blindCtx = g.RumbleRank.categoryContext(legacy, GAMES);
ok("failing that, the slug present throughout is the category",
   blindCtx.primaryOf(legacy[2]) === "gaming" && blindCtx.subOf(legacy[2]) === "atelier-ryza");

ok("a selection naming metrics that no longer exist falls back",
   historyModel(played, ["cr:sea-of-stars", "cr:atelier-ryza"], GAMES).lines.length > 0,
   historyModel(played, ["cr:sea-of-stars"], GAMES).lines.map((l) => l.meta.key));

// Dots stop once they would merge into a caterpillar.
const many = [];
for (let i = 0; i < 120; i++) many.push({ t: T + i * 30, v: 100 + i, r: i % 2 ? 3 : 4 });
ok("a dense sparse series drops its dots", !historySvg(many, null, ["v", "r"]).includes("hs-dot"));
ok("...but a countable one keeps them", historySvg(real, null, ["v", "r"]).includes("hs-dot"));

ok("overlays stay inside the plot", (() => {
  const m = historyModel(rich, ["v", "c", "e"]);
  const line = m.lines.find((l) => l.meta.key === "e");
  return line.pts.every((p) => {
    const y = line.y(p.value);
    return y >= m.pad.t && y <= m.pad.t + m.plotH;
  });
})());

const chatOnly = historyModel(rich, ["c"]);
ok("a lone metric claims the left axis", chatOnly.leftMeta && chatOnly.leftMeta.key === "c", chatOnly.leftMeta);
ok("...and gets labelled gridlines", historySvg(rich, null, ["c"]).includes("ha-l"));
ok("no rank chosen means nothing on the right",
   historyModel(rich, ["c"]).axisLabels.every((l) => l.side === "left"));

const catOnly = historyModel(rich, ["cr:primary"]);
ok("a category rank is invertible like the global one", catOnly.lines[0].meta.invert === true);
ok("category ranks draw", historySvg(rich, null, ["cr:primary"]).includes("hs-dot"));

const flatChat = historyModel([{ t: T, c: 5 }, { t: T + 30, c: 5 }], ["c", "m"]);
ok("a flat overlay does not divide by zero", !Number.isNaN(flatChat.lines[0].y(5)));
ok("a chosen metric the series lacks is simply absent", flatChat.lines.length === 1,
   flatChat.lines.map((l) => l.meta.key));
ok("an empty choice falls back to the default pair", historyModel(rich, []).lines.map((l) => l.meta.key).join(",") === "v,r");

// --- catching a mid-stream game change ---------------------------------------

const NAMES = { gaming: "Gaming", "sea-of-stars": "Sea of Stars", "atelier-ryza": "Atelier Ryza" };
const swapped = [
  { t: T, cr: { gaming: 5, "sea-of-stars": 2 } },
  { t: T + 60, v: 10 },
  { t: T + 120, cr: { gaming: 4, "sea-of-stars": 2 } },
  { t: T + 180, cr: { gaming: 4, "atelier-ryza": 1 } },
  { t: T + 240, cr: { gaming: 3, "atelier-ryza": 1 } },
];
const swaps = categorySwitches(swapped, NAMES);
ok("a game swap is caught", swaps.length === 1, swaps);
ok("...at the first rank that shows it", swaps[0].t === T + 180, swaps[0].t);
ok("...naming what it moved to", swaps[0].added.join() === "Atelier Ryza", swaps[0].added);
ok("...and what it left", swaps[0].removed.join() === "Sea of Stars", swaps[0].removed);
ok("a steady stream reports no swaps",
   categorySwitches([{ t: T, cr: { gaming: 5 } }, { t: T + 60, cr: { gaming: 4 } }], NAMES).length === 0);
ok("a rank change alone is not a swap",
   categorySwitches([{ t: T, cr: { gaming: 5 } }, { t: T + 60, cr: { gaming: 1 } }], NAMES).length === 0);
ok("the first ranked point is a baseline, not a swap",
   categorySwitches([{ t: T, cr: { gaming: 5 } }], NAMES).length === 0);
ok("samples without categories are skipped, not read as leaving one",
   categorySwitches([{ t: T, cr: { gaming: 5 } }, { t: T + 30, v: 9 }, { t: T + 60, cr: { gaming: 5 } }], NAMES).length === 0);
ok("adding a second category counts", (() => {
  const added = categorySwitches([{ t: T, cr: { gaming: 5 } }, { t: T + 60, cr: { gaming: 5, "atelier-ryza": 2 } }], NAMES);
  return added.length === 1 && added[0].added.join() === "Atelier Ryza" && !added[0].removed.length;
})());
ok("an unnamed slug is tidied rather than printed raw",
   categorySwitches(swapped)[0].added.join() === "Atelier Ryza",
   categorySwitches(swapped)[0].added);
ok("...and the slug is still reported for machines",
   categorySwitches(swapped)[0].added_slugs.join() === "atelier-ryza");

const swapSvg = historySvg(swapped, null, ["cr:gaming"], NAMES);
ok("the swap is marked on the chart", swapSvg.includes("hswitch"));
ok("...and labelled with the new game", swapSvg.includes("→ Atelier Ryza"));
ok("a chart with no swaps has no markers", !historySvg(real, null, ["v", "r"]).includes("hswitch"));

// Events sit on a rail above the plot, not among the lines.
const railed = historyModel(swapped, ["cr:gaming"], NAMES);
ok("a rail is reserved above the plot", railed.headH > 0 && railed.pad.t > 14, [railed.headH, railed.pad.t]);
ok("no events means no wasted rail", historyModel(real, ["v"]).headH === 0);
ok("the label sits above the plot", (() => {
  const y = Number(swapSvg.match(/hswitch-label" x="[\d.]+" y="([\d.]+)"/)[1]);
  return y < railed.pad.t;
})());
ok("the marker still spans the plot", (() => {
  const line = swapSvg.match(/class="hswitch" x1="[\d.]+" y1="([\d.]+)" x2="[\d.]+" y2="([\d.]+)"/);
  return Number(line[1]) === railed.pad.t && Number(line[2]) === railed.pad.t + railed.plotH;
})());

const crowdedEvents = historyModel([
  { t: T, cr: { gaming: 4, "sea-of-stars": 1 } },
  { t: T + 60, cr: { gaming: 4, "atelier-ryza": 1 } },
  { t: T + 120, cr: { gaming: 4, "chrono-trigger": 1 } },
  { t: T + 1200, v: 10 },
], ["cr:gaming"]);
ok("switches landing together are nudged apart",
   crowdedEvents.events.some((e) => e.moved), crowdedEvents.events.map((e) => [e.at, e.x]));
ok("...and tethered back to when they happened",
   (historySvg([
     { t: T, cr: { gaming: 4, "sea-of-stars": 1 } },
     { t: T + 60, cr: { gaming: 4, "atelier-ryza": 1 } },
     { t: T + 120, cr: { gaming: 4, "chrono-trigger": 1 } },
     { t: T + 1200, v: 10 },
   ], null, ["cr:gaming"]).match(/hswitch-leader/g) || []).length >= 1);
ok("...without running off the right edge",
   crowdedEvents.events.every((e) => e.x < crowdedEvents.W - crowdedEvents.pad.r),
   crowdedEvents.events.map((e) => e.x));

// --- a stream recorded before it started -----------------------------------------

const PRE = [
  { t: T, v: 3, st: 1, sc: T + 600 },
  { t: T + 120, v: 9, st: 1 },
  { t: T + 240, v: 14, st: 1 },
  { t: T + 360, v: 40, r: 120, n: 800, st: 2 },
  { t: T + 480, v: 66, r: 98, n: 800 },
];
ok("the moment it went live requires a confirmed live sample",
   wentLiveAt(PRE) === T + 360, wentLiveAt(PRE));
ok("a stream that never waited has no such moment", wentLiveAt(real) === null);
ok("one still waiting has not gone live", wentLiveAt(PRE.slice(0, 3)) === null);
const preSvg = historySvg(PRE, T + 360, ["v", "r"]);
ok("the start is marked on the rail", preSvg.includes(">went live<"), preSvg.slice(0, 60));
ok("the wait is described",
   historyCaption({ points: PRE, started_at: T + 360, last_at: T + 480, tracked: true, sample_seconds: 30 },
     { now: T + 500 }).includes("of pre-stream"));
ok("...and while it is still waiting, said plainly",
   historyCaption({ points: PRE.slice(0, 3), last_at: T + 240, tracked: true, sample_seconds: 30 },
     { now: T + 250 }).includes("waiting to start"));

// --- the climate draws with the same chart ------------------------------------------

const WEATHER = [];
for (let i = 0; i < 48; i++) {
  WEATHER.push({ t: T + i * 1800, n: 780 + i, v: 20000 + i * 90, w: 470 + i, md: 1, p9: 21,
    mx: 8300 + i * 5, av: 26.3, b: [329, 179, 83, 63, 78, 22, 23, 11, 8, 0, 3, 1] });
}
const weatherSeries = {
  points: WEATHER,
  buckets: [{ min: 0, max: 0 }, { min: 1, max: 2 }, { min: 3, max: 5 }, { min: 6, max: 10 },
            { min: 11, max: 25 }, { min: 26, max: 50 }, { min: 51, max: 100 }, { min: 101, max: 250 },
            { min: 251, max: 500 }, { min: 501, max: 1000 }, { min: 1001, max: 2500 }, { min: 2501, max: null }],
  persisted: true,
};
const weatherSvg = historySvg(WEATHER, null, ["n", "v", "mx"], {}, {}, null, CLIMATE_METRICS);
ok("a different metric registry draws", (weatherSvg.match(/hs-line/g) || []).length === 3);
ok("...without NaN", !/NaN/.test(weatherSvg));
ok("...and with numbers on the side", (weatherSvg.match(/ha-metric/g) || []).length > 2);
ok("the climate caption reads plainly", climateCaption(weatherSeries).startsWith("827 live right now"),
   climateCaption(weatherSeries).slice(0, 40));
ok("the distribution draws a bar per bucket",
   (climateBarsHtml(weatherSeries).match(/chart-col/g) || []).length === 12);
ok("...and says how many have nobody watching",
   climateBarsHtml(weatherSeries).includes("nobody watching"));
ok("no readings, no bars", climateBarsHtml({ points: [], buckets: [] }) === "");

// --- crowded numbers get pushed apart and tethered ---------------------------

const crowded = historyModel([{ t: T, v: 1800, c: 30 }, { t: T + 30, v: 1400, c: 12 }], ["v", "c"]);
const moved = crowded.axisLabels.filter((l) => l.moved);
ok("labels that would overlap are moved", moved.length === 2, crowded.axisLabels.map((l) => l.text + "@" + l.y.toFixed(0)));
ok("...by enough to read them", crowded.axisLabels
  .filter((l) => l.side === "left")
  .sort((a, b) => a.y - b.y)
  .every((l, i, all) => i === 0 || l.y - all[i - 1].y >= 11.9));
ok("a moved label remembers the height it describes", moved.every((l) => Math.abs(l.y - l.at) > 1.5));
ok("each moved label gets a leader line",
   (historySvg([{ t: T, v: 1800, c: 30 }, { t: T + 30, v: 1400, c: 12 }], null, ["v", "c"]).match(/ha-leader/g) || []).length === 2);
ok("a leader ends at the true height", (() => {
  const svg = historySvg([{ t: T, v: 1800, c: 30 }, { t: T + 30, v: 1400, c: 12 }], null, ["v", "c"]);
  const pts = svg.match(/class="ha-leader"[^>]*points="([^"]+)"/)[1].split(" ");
  const label = crowded.axisLabels.find((l) => l.moved);
  return Math.abs(Number(pts[2].split(",")[1]) - label.at) < 0.2;
})());
ok("nothing is tethered when nothing collides",
   historyModel([{ t: T, v: 100 }, { t: T + 30, v: 200 }], ["v"]).axisLabels.every((l) => !l.moved));
ok("pushed labels stay inside the chart", (() => {
  const m = historyModel([{ t: T, v: 10, c: 10, e: 10, m: 10, l: 10 }, { t: T + 30, v: 11, c: 11, e: 11, m: 11, l: 11 }],
    ["v", "c", "e", "m", "l"]);
  return m.axisLabels.every((label) => label.y >= m.pad.t - 3 && label.y <= m.pad.t + m.plotH + 7);
})());

// --- rank on a log scale -----------------------------------------------------

const climb = [{ t: T, r: 1 }, { t: T + 30, r: 2 }, { t: T + 60, r: 4 }, { t: T + 90, r: 41 }, { t: T + 120, r: 300 }];
const climbModel = historyModel(climb, ["r"], null, { logRank: true, anchorTop: true });
const logged = climbModel.lines[0];
const depth = (r) => (logged.y(r) - climbModel.pad.t) / climbModel.plotH;

ok("#1 sits at the very top", depth(1) === 0, depth(1));
ok("every doubling drops the same distance",
   Math.abs((depth(4) - depth(2)) - (depth(2) - depth(1))) < 0.001,
   [depth(1), depth(2), depth(4)]);
ok("the climb to #1 outweighs drift far down",
   depth(2) - depth(1) > depth(300) - depth(200),
   [depth(2) - depth(1), depth(300) - depth(200)]);
ok("nothing escapes the plot", depth(1) >= 0 && depth(500) <= 1.0001, depth(500));
ok("a rank below #1 cannot invert the scale", logged.y(0) === logged.y(1));

const linear = historyModel(climb, ["r"], null, { logRank: false }).lines[0];
const linDepth = (r) => (linear.y(r) - climbModel.pad.t) / climbModel.plotH;
ok("linear can be switched back on", linDepth(2) < 0.01 && linDepth(300) > 0.99,
   [linDepth(2), linDepth(300)]);

const unanchored = historyModel([{ t: T, r: 40 }, { t: T + 30, r: 44 }], ["r"], null, { anchorTop: false });
ok("unanchored fills the box with the range that happened",
   unanchored.lines[0].y(40) === unanchored.pad.t, unanchored.lines[0].y(40));
ok("anchored keeps #1 above a stream that never got near it",
   historyModel([{ t: T, r: 40 }, { t: T + 30, r: 44 }], ["r"], null, { anchorTop: true }).axisLabels[0].text === "#1");

ok("log ticks are round numbers", logTicks(1, 500).every((v) => /^[125]0*$/.test(String(v))), logTicks(1, 500));
ok("log ticks keep both ends", logTicks(1, 47)[0] === 1 && logTicks(1, 47).slice(-1)[0] === 47);
ok("log bound rounds up to 1/2/5", [logBound(3), logBound(41), logBound(300), logBound(664)].join(",") === "5,50,500,1000",
   [logBound(3), logBound(41), logBound(300), logBound(664)]);

// A second rank line follows the same rule.
const twoRanks = historyModel(
  [
    { t: T, r: 2, cr: { gaming: 1, "sea-of-stars": 1 }, cp: "gaming" },
    { t: T + 30, r: 64, cr: { gaming: 8, "sea-of-stars": 4 }, cp: "gaming" },
  ],
  ["r", "cr:primary"], null, { logRank: true, anchorTop: true }
);
const overlay = twoRanks.lines[1];
const oDepth = (v) => (overlay.y(v) - twoRanks.pad.t) / twoRanks.plotH;
ok("a second rank line is logarithmic on the shared axis too",
   Math.abs((oDepth(4) - oDepth(2)) - (oDepth(2) - oDepth(1))) < 0.001,
   [oDepth(1), oDepth(2), oDepth(4)]);

// --- counts on one scale ------------------------------------------------------
// Chatters against viewers, rather than against themselves: a chat line that
// fills its own band reads like a busy chat when it is thirty people out of two
// thousand.

const BUSY = [];
for (let i = 0; i < 20; i++) BUSY.push({ t: T + i * 30, v: 1700 + i * 8, c: 30 + (i % 7), e: 1.9 });
const ownScales = historyModel(BUSY, ["v", "c"], null, {});
const sharedScale = historyModel(BUSY, ["v", "c"], null, { sharedCounts: true });
const depthOf = (m, key, value) =>
  (m.lines.find((l) => l.meta.key === key).y(value) - m.pad.t) / m.plotH;

ok("apart, chatters fill their own band", depthOf(ownScales, "c", 35) < 0.5,
   depthOf(ownScales, "c", 35));
ok("together, chatters sit near the floor", depthOf(sharedScale, "c", 35) > 0.9,
   depthOf(sharedScale, "c", 35));
ok("...on the very same scale as viewers",
   sharedScale.lines[0].y === sharedScale.lines[1].y);
ok("...reading the same value the same way",
   sharedScale.lines[0].y(500) === sharedScale.lines[1].y(500));
ok("the shared axis belongs to neither, so it is uncoloured",
   sharedScale.axisLabels.filter((l) => l.side === "left").every((l) => l.color === null),
   sharedScale.axisLabels.filter((l) => l.side === "left"));
ok("the legend says they share", historySvg(BUSY, null, ["v", "c"], null, { sharedCounts: true })
   .includes("counts share one scale"));

// A percentage cannot join them: 2% against 1,800 is a line on the axis.
const withPercent = historyModel(BUSY, ["v", "c", "e"], null, { sharedCounts: true });
ok("a percentage keeps its own band",
   withPercent.lines.find((l) => l.meta.key === "e").shared !== true);
ok("...and its own coloured numbers",
   withPercent.axisLabels.some((l) => l.color && l.text.includes("%")),
   withPercent.axisLabels.map((l) => l.text));
ok("one count alone still gets the full axis",
   historyModel(BUSY, ["v"], null, { sharedCounts: true }).lines[0].solo === true);
ok("sharing respects counts-from-zero",
   historyModel(BUSY, ["v", "c"], null, { sharedCounts: true, zeroBase: true })
     .axisLabels.some((l) => l.text === "0"));
// Fitting can only show when the sharing lines are of a similar size: viewers
// in the thousands beside thirty chatters round down to a floor of zero either
// way, which is honest rather than broken.
const CLOSE = [];
for (let i = 0; i < 10; i++) CLOSE.push({ t: T + i * 30, v: 1700 + i, c: 1500 + i });
ok("...and fitting when that is off", (() => {
  const fitted = historyModel(CLOSE, ["v", "c"], null, { sharedCounts: true, zeroBase: false });
  return !fitted.axisLabels.some((l) => l.text === "0");
})(), historyModel(CLOSE, ["v", "c"], null, { sharedCounts: true, zeroBase: false })
  .axisLabels.map((l) => l.text));
ok("...where it uses the range they actually occupy", (() => {
  const fitted = historyModel(CLOSE, ["v", "c"], null, { sharedCounts: true, zeroBase: false });
  const spread = Math.abs(fitted.lines[0].y(1700) - fitted.lines[1].y(1500));
  return spread > fitted.plotH * 0.5;
})());
ok("the toggle is off by default", historyModel(BUSY, ["v", "c"]).lines[0].shared !== true);

// --- counts, from zero or fitted --------------------------------------------

const tight = [{ t: T, v: 1400 }, { t: T + 30, v: 1600 }, { t: T + 60, v: 1800 }];
const zeroed = historyModel(tight, ["v"]).lines[0];
const fitted = historyModel(tight, ["v"], null, { zeroBase: false }).lines[0];
const spread = (line) => Math.abs(line.y(1400) - line.y(1800));
ok("zero-based flattens a stream that never dips", spread(zeroed) < spread(fitted) / 2,
   [spread(zeroed), spread(fitted)]);
ok("fitted uses the whole box", spread(fitted) > historyModel(tight, ["v"]).plotH * 0.6, spread(fitted));
ok("fitted still labels round numbers",
   historyModel(tight, ["v"], null, { zeroBase: false }).axisLabels.every((l) => /^[\d,]+$/.test(l.text)),
   historyModel(tight, ["v"], null, { zeroBase: false }).axisLabels.map((l) => l.text));

// --- wall clock and stream runtime together ----------------------------------

const STARTED = T - 3600 * 2 - 15 * 60; // live for 2h15m when the series starts
const withStart = historySvg(real, STARTED);
ok("axis keeps the wall clock", (withStart.match(/\d{1,2}:\d{2}/g) || []).length >= 5);
ok("axis gains the runtime", withStart.includes("2h 15m in"), withStart.match(/\dh \d{2}m in/g));
ok("runtime advances across the axis", (withStart.match(/ha-into/g) || []).length === 5);
ok("no runtime labels without a start", !historySvg(real).includes("ha-into"));

ok("elapsed under an hour is plain minutes", elapsedLabel(48 * 60) === "48m", elapsedLabel(48 * 60));
ok("elapsed pads the minutes", elapsedLabel(3600 + 4 * 60) === "1h 04m", elapsedLabel(3600 + 4 * 60));
ok("elapsed rolls over to days", elapsedLabel(51 * 3600) === "2d 3h", elapsedLabel(51 * 3600));
ok("zero is 0m, not blank", elapsedLabel(0) === "0m");
ok("a negative start is refused", elapsedLabel(-5) === "");
ok("an unknown start is refused", elapsedLabel(null) === "" && elapsedLabel(undefined) === "");

// --- reading the cursor back into a sample -----------------------------------

const model = historyModel(real);
ok("cursor at the left edge finds the first sample", nearestIndex(real, model.timeAt(model.pad.l)) === 0);
ok("cursor at the right edge finds the last", nearestIndex(real, model.timeAt(model.W - model.pad.r)) === real.length - 1);
ok("cursor mid-chart snaps to the nearest sample", nearestIndex(real, T + 30) === 1, nearestIndex(real, T + 30));
ok("ties go to the earlier sample", nearestIndex([{ t: 0 }, { t: 10 }], 5) === 0);
ok("a time before the series clamps to the start", nearestIndex(real, T - 500) === 0);
ok("a time after it clamps to the end", nearestIndex(real, T + 5000) === real.length - 1);
ok("an empty series has no nearest", nearestIndex([], 5) === -1);
ok("x and timeAt are inverses", Math.abs(model.timeAt(model.x(T + 57)) - (T + 57)) < 0.01);

// --- reading a recording rather than the live stream -------------------------
// The tabs, the recordings list and the polling rules are DOM-bound and cannot
// be reached from this harness (it fakes only window and location) — they are
// covered by the manual pass in the plan's verification section.

const RUN_START = T - 3600 * 6;
const recorded = [];
for (let i = 0; i < 400; i++) recorded.push({ t: T + i * 30, v: 30 + (i % 11) });
recorded[0].r = 41;
recorded[0].s = RUN_START;
recorded[0].cp = "gaming";
recorded[0].cr = { gaming: 6, "sea-of-stars": 2 };
recorded[399].r = 38;

const asLive = { livestream_status: 2, points: recorded, started_at: RUN_START, last_at: T + 399 * 30, sample_seconds: 30, tracked: true, persisted: true };
const asPast = { ...asLive, tracked: false };

ok("a live stream is still running", historyCaption(asLive, { now: T + 399 * 30 + 20 }).startsWith("live since"));
ok("a past recording ran, in the past tense", historyCaption(asPast, { now: T + 999999 }).includes(" run · "));
ok("...and is not measured against the clock", !historyCaption(asPast, { now: T + 999999 }).includes("running"));
ok("a partial recording says so", historyCaption(asPast, { now: T + 999999 }).startsWith("3.3 h of a "),
   historyCaption(asPast, { now: T + 999999 }).slice(0, 40));
ok("a whole run just says how long it ran",
   historyCaption({ ...asPast, started_at: T - 10 }, { now: T + 999999 }).startsWith("ran "));
ok("no NaN in any caption", !/NaN|Infinity|undefined/.test(
  historyCaption(asPast, { now: T + 999999 }) + historyCaption(asLive, { now: T + 400 * 30 })));
ok("a caption with no points is empty", historyCaption({ points: [] }, {}) === "");

ok("sampling that stopped means it ended", seriesIsLive(asLive, T + 399 * 30 + 5000) === false);
ok("...but fresh confirmed live status means it is live", seriesIsLive(asLive, T + 399 * 30 + 20) === true);
ok("a recording is never live", seriesIsLive(asPast, T + 399 * 30 + 5) === false);
/* ...but freshness is a separate question, and the one that matters for a
 * recording the server is writing to right now. */
ok("a series written to seconds ago is fresh",
   g.RumbleRank.seriesIsFresh(asPast, T + 399 * 30 + 5) === true);
ok("...and one abandoned an hour ago is not",
   g.RumbleRank.seriesIsFresh(asPast, T + 399 * 30 + 3600) === false);
ok("nothing recorded is not live", seriesIsLive({ points: [] }, T) === false);

ok("the primary slug comes from the points", primarySlugFromPoints(recorded) === "gaming");
ok("...and is null when never recorded", primarySlugFromPoints([{ t: T, v: 1 }]) === null);

ok("a recording is named", recordingLabel({ video_id: "1", title: "A stream" }) === "A stream");
ok("...or identified", recordingLabel({ video_id: "443991722" }) === "Video 443991722");

// A recording of a stream that is still running should be picked back up, not
// read as history — but asking Rumble about every recording it has ever kept
// is not worth it, so only the plausible ones are probed.
const RECENT = { video_id: "1", url: "https://rumble.com/v1.html", last_at: T };
ok("a recording sampled just now might still be live", maybeStillLive(RECENT, T + 60));
ok("...one from yesterday is not", maybeStillLive(RECENT, T + 90000) === false);
ok("...the tracked stream is not a candidate", maybeStillLive({ ...RECENT, tracked: true }, T + 60) === false);
ok("...nor one with no link to rank", maybeStillLive({ video_id: "1", last_at: T }, T + 60) === false);
ok("...nor one that recorded nothing", maybeStillLive({ video_id: "1", url: "x" }, T + 60) === false);
ok("a slug is link enough", maybeStillLive({ video_id: "1", slug: "v7ein4w", last_at: T }, T + 60));

ok("a url is used as given", recordingUrl(RECENT) === "https://rumble.com/v1.html");
ok("...or built from the slug", recordingUrl({ slug: "v7ein4w" }) === "https://rumble.com/v7ein4w.html");
ok("...and is null when there is neither", recordingUrl({ video_id: "1" }) === null);

ok("export urls carry the stream", historyExportUrl("", "443991722", "csv").includes("video_id=443991722"));
ok("...and the format", historyExportUrl("", "1", "json").includes("format=json"));
ok("...and the window when there is one", historyExportUrl("", "1", "csv", { minutes: 1440 }).includes("minutes=1440"));
ok("...and nothing when there is not", !historyExportUrl("", "1", "csv", {}).includes("minutes"));
ok("an id that needs escaping is escaped", historyExportUrl("", "a b", "csv").includes("a%20b"));

// A day of samples still has to draw.
const day = [];
for (let i = 0; i < 2880; i++) day.push({ t: T + i * 30, v: 500 + (i % 97), ...(i % 120 === 0 ? { r: 20 + (i % 5) } : {}) });
const daySvg = historySvg(day, T, ["v", "r"]);
ok("a 24h series renders", daySvg.includes("hs-line") && !/NaN/.test(daySvg));
ok("...without a caterpillar of dots", !daySvg.includes("hs-dot"));

// Nobody chatting is a fact, not a missing value: it belongs on the floor.
// Drawn across the middle it reads as an ordinary amount of chat.
const silent = historyModel(
  [{ t: T, v: 60, c: 0, m: 0, e: 0 }, { t: T + 30, v: 61, c: 0, m: 0, e: 0 }],
  ["v", "c", "m", "e"],
);
const floorY = silent.pad.t + silent.plotH * 0.92;
for (const key of ["c", "m", "e"]) {
  const line = silent.lines.find((l) => l.meta.key === key);
  ok(`${key} at zero throughout sits on the floor`, Math.abs(line.y(0) - floorY) < 0.5,
     [line.y(0), floorY]);
}
// A flat line anywhere else still gets the middle: 174 likes is not the most
// or the fewest likes possible, and we have nothing to say where it sits.
const steady = historyModel([{ t: T, v: 60, l: 174 }, { t: T + 30, v: 61, l: 174 }], ["v", "l"]);
const likes = steady.lines.find((l) => l.meta.key === "l");
ok("a flat non-zero series is still centred",
   Math.abs(likes.y(174) - (steady.pad.t + steady.plotH / 2)) < 0.5, likes.y(174));
// Chat that starts silent and picks up is a range like any other.
const woke = historyModel([{ t: T, c: 0 }, { t: T + 30, c: 12 }], ["c"]);
ok("silence that ends is scaled normally", woke.lines[0].y(0) > woke.lines[0].y(12));

// --- searching and paging the recordings list ---------------------------------

const LIST = [
  { video_id: "1", title: "Wheel Spin Saturdays", channel: "Cancel This Podcast",
    slug: "v7ein4w", categories: { gaming: "Gaming", "sea-of-stars": "Sea of Stars" },
    recording: true },
  { video_id: "2", title: "Live Q&A - 9PM Eastern", channel: "PhilGodlewski",
    slug: "v7eic5m", categories: { news: "News" } },
  { video_id: "3", title: "| Game & Rant Episode 7 |", channel: "GameandRant",
    slug: "v7eiuc2", categories: { gaming: "Gaming" } },
  { video_id: "444012276", channel: "JokerEffect", slug: "v7ej2zu", categories: {} },
];
const ids = (list) => list.map((e) => e.video_id).join(",");

ok("no query keeps everything", filterRecordings(LIST, {}).length === 4);
ok("a title word matches", ids(filterRecordings(LIST, { query: "wheel" })) === "1");
ok("...case does not matter", ids(filterRecordings(LIST, { query: "WHEEL" })) === "1");
ok("a channel matches", ids(filterRecordings(LIST, { query: "godlewski" })) === "2");
ok("a category label matches", ids(filterRecordings(LIST, { query: "gaming" })) === "1,3");
ok("an id matches, which is all an untitled recording has",
   ids(filterRecordings(LIST, { query: "444012276" })) === "444012276");
ok("a slug matches", ids(filterRecordings(LIST, { query: "v7eic5m" })) === "2");
// Every word, not any: typing more has to narrow.
ok("two words both have to match", ids(filterRecordings(LIST, { query: "gaming stars" })) === "1");
ok("...across fields", ids(filterRecordings(LIST, { query: "gaming rant" })) === "3");
ok("a word that matches nothing empties the list",
   filterRecordings(LIST, { query: "gaming zebra" }).length === 0);
ok("stray spaces are not a term", filterRecordings(LIST, { query: "  " }).length === 4);
ok("an entry with no title or categories does not throw",
   filterRecordings([{ video_id: "9" }], { query: "x" }).length === 0);
ok("nothing at all is an empty list", filterRecordings(null, { query: "x" }).length === 0);

ok("the live filter keeps what is recording",
   ids(filterRecordings(LIST, { filter: "live" })) === "1");
ok("...and tracked counts as live",
   ids(filterRecordings([{ video_id: "5", tracked: true }], { filter: "live" })) === "5");
ok("the past filter drops it", ids(filterRecordings(LIST, { filter: "past" })) === "2,3,444012276");
ok("filter and query narrow together",
   filterRecordings(LIST, { filter: "past", query: "gaming" }).length === 1);

const pages37 = Array.from({ length: 37 }, (_, i) => ({ video_id: String(i + 1) }));
const p1 = pageOf(pages37, 1, 12);
ok("a page is the size asked for", p1.items.length === 12);
ok("...starting at the start", p1.items[0].video_id === "1");
ok("...and says where it is", p1.first === 1 && p1.last === 12 && p1.total === 37,
   [p1.first, p1.last, p1.total]);
ok("...and how pages37 there are", p1.pages === 4, p1.pages);
const p4 = pageOf(pages37, 4, 12);
ok("the last page is the remainder", p4.items.length === 1 && p4.last === 37,
   [p4.items.length, p4.last]);
// Filtering while standing on a page that no longer exists has to land
// somewhere, and the last page beats an empty one.
ok("a page past the end is clamped", pageOf(pages37, 99, 12).page === 4);
ok("a page before the start is clamped", pageOf(pages37, -3, 12).page === 1);
ok("a page that is not a number is the first", pageOf(pages37, undefined, 12).page === 1);
const none = pageOf([], 1, 12);
ok("an empty list is one empty page", none.pages === 1 && none.items.length === 0);
ok("...counted from zero, not one", none.first === 0 && none.last === 0, [none.first, none.last]);
ok("a short list does not page", pageOf(pages37.slice(0, 5), 1, 12).pages === 1);
// A page size of zero is not a page of nothing: fall back to the usual size.
ok("a page size of zero falls back to the default", pageOf(pages37, 1, 0).items.length === 12);

ok("the haystack is lowercased", recordingHaystack({ title: "LOUD" }) === "loud");
ok("...and empty for nothing", recordingHaystack(null) === "");

// --- the account dropdown -------------------------------------------------------

const OWNED = [
  { video_id: "1", channel: "Cancel This Podcast",
    channel_url: "https://rumble.com/c/CancelThisPodcast?e9s=src_v1_cbl" },
  { video_id: "2", channel: "Cancel This Podcast",
    channel_url: "https://rumble.com/c/CancelThisPodcast/" },
  { video_id: "3", channel: "PhilGodlewski", channel_url: "https://rumble.com/c/PhilGodlewski" },
  { video_id: "4" },
];
// The same channel arrives spelt three ways: with tracking parameters, with a
// trailing slash, and bare. Compared raw it would be three accounts.
ok("one channel however it is spelt", recordingChannels(OWNED).length === 2,
   recordingChannels(OWNED));
ok("...counted together", recordingChannels(OWNED)[0].count === 2, recordingChannels(OWNED));
ok("...and named, not urled", recordingChannels(OWNED)[0].label === "Cancel This Podcast");
ok("accounts are listed alphabetically",
   recordingChannels(OWNED).map((c) => c.label).join(",") === "Cancel This Podcast,PhilGodlewski");
ok("a recording with no channel is not an account", recordingChannels(OWNED).length === 2);
ok("no recordings, no accounts", recordingChannels([]).length === 0);

const cancel = recordingChannelKey(OWNED[0]);
ok("picking an account keeps only its recordings",
   ids(filterRecordings(OWNED, { channel: cancel })) === "1,2");
ok("...and a channel name alone still matches",
   filterRecordings([{ video_id: "9", channel: "Solo" }], { channel: "solo" }).length === 1);
ok("account and search narrow together",
   filterRecordings(
     [{ video_id: "1", channel: "A", title: "keep" }, { video_id: "2", channel: "A", title: "drop" }],
     { channel: "a", query: "keep" }
   ).length === 1);

// --- sorting --------------------------------------------------------------------

const MIXED = [
  { video_id: "a", first_at: 300, peak_viewers: 90, duration_seconds: 60, best_rank: 12 },
  { video_id: "b", first_at: 100, peak_viewers: 7000, duration_seconds: 9000, best_rank: 3 },
  { video_id: "c", first_at: 200, peak_viewers: 40, duration_seconds: 3600, best_rank: 400 },
];
ok("newest first", ids(sortRecordings(MIXED, "recent")) === "a,c,b");
ok("biggest audience first", ids(sortRecordings(MIXED, "audience")) === "b,a,c");
ok("longest run first", ids(sortRecordings(MIXED, "runtime")) === "b,c,a");
// The one sort that reads the other way round: #1 is the best there is.
ok("best rank is the lowest number", ids(sortRecordings(MIXED, "rank")) === "b,a,c");
ok("an unknown sort leaves the order alone", ids(sortRecordings(MIXED, "nonsense")) === "a,b,c");
ok("sorting does not mutate the list", ids(MIXED) === "a,b,c");

// A recording with no rank is not rank zero, and not the worst rank either.
// Sorted as a number it would either be crowned or buried; it belongs after
// everything that can be compared at all.
const GAPPY = [
  { video_id: "none1" },
  { video_id: "ranked", best_rank: 40, peak_viewers: 10, duration_seconds: 5, first_at: 5 },
  { video_id: "none2" },
  { video_id: "better", best_rank: 2, peak_viewers: 900, duration_seconds: 50, first_at: 9 },
];
for (const key of ["rank", "audience", "runtime", "recent"]) {
  ok(`${key} puts what it cannot measure last`,
     ids(sortRecordings(GAPPY, key)).endsWith("none1,none2"), ids(sortRecordings(GAPPY, key)));
}
ok("...with the measured ones still in order",
   ids(sortRecordings(GAPPY, "rank")).startsWith("better,ranked"));
ok("a tie keeps the order it came in",
   ids(sortRecordings([{ video_id: "x", best_rank: 5 }, { video_id: "y", best_rank: 5 }], "rank"))
     === "x,y");
ok("rank zero is a rank, not a gap",
   ids(sortRecordings([{ video_id: "z" }, { video_id: "top", best_rank: 0 }], "rank")) === "top,z");
ok("nothing to sort does not throw", sortRecordings(null, "rank").length === 0);

// --- separate units, truthful bars, gaps, and causal cursor readings ----------
const api = g.RumbleRank;
const panels = api.historyPanels(real, ["v", "r", "e", "m"]);
ok("different units never overlay in the panel layout", panels.length === 4 && panels.every((p) => p.keys.length === 1));
const rankPanels = api.historyPanels(rich, ["r", "cr:primary", "cr:sub"]);
ok("rank metrics stay together", rankPanels.length === 1 && rankPanels[0].id === "ranks");
const narrow = historySvg(real, T, ["v"], null, { width: 360 });
ok("narrow charts reduce time-label density", (narrow.match(/class="hg hg-t"/g) || []).length === 3);
const broken = [{ t: T, v: 3 }, { t: T + 30, v: 4 }, { t: T + 60, v: 5 }, { t: T + 900, v: 8 }, { t: T + 930, v: 9 }];
ok("an outage breaks the line and area", (historySvg(broken, T, ["v"]).match(/class="hs-line"/g) || []).length === 2 && (historySvg(broken, T, ["v"]).match(/class="hv-fill"/g) || []).length === 2);
ok("normal sparse rank cadence stays connected", api.metricSegments([{t:T}, {t:T+300}, {t:T+600}]).length === 1);
ok("cursor never borrows a future reading", api.readingAtOrBefore([{t:T}, {t:T+300}], T+290) === 0);
ok("cursor before first measurement has no reading", api.readingAtOrBefore([{t:T+300}], T) === -1);
ok("cursor at a measurement uses that measurement", api.readingAtOrBefore([{t:T}, {t:T+300}], T+300) === 1);
const bands = api.viewerHistogram([0, 1, 5, 6, 10, 11, 25, 26, 100, 101, 500, 501, 2500, 2501].map(watching_now => ({watching_now})), 2501);
ok("eight audience bands preserve all streams at boundaries", bands.length === 8 && bands.reduce((n,b) => n+b.count, 0) === 14 && bands[7].isYou);
ok("detailed distribution remains available", api.viewerHistogram([], null, null, true).length === 20);
const zeros = climateBarsHtml({points:[{b:[10000,0,1]}], buckets:[{min:0,max:0},{min:1,max:1},{min:2,max:null}]});
const heights = [...zeros.matchAll(/height:([\d.]+)px/g)].map(m => Number(m[1]));
ok("empty bands have zero height and small bands are proportional", heights[1] === 0 && Math.abs(heights[2]/heights[0] - 1/10000) < 1e-9);
const defaultFit = historyModel([{t:T,r:40},{t:T+30,r:44}], ["r"]);
ok("default rank axis fits observed linear positions", defaultFit.axisLabels[0].text === "#40" && Math.abs(defaultFit.lines[0].y(42) - (defaultFit.pad.t + defaultFit.plotH/2)) < 1e-9);

const archiveWindow = api.historyWindow(15, { last_at: T });
ok("past ranges end at the final recorded sample", archiveWindow.since === T - 900 && archiveWindow.until === T && !archiveWindow.minutes);
ok("live recordings keep rolling ranges", api.historyWindow(15, { last_at: T, recording: true }).minutes === 15);
ok("tracked streams keep rolling ranges", api.historyWindow(60, null).minutes === 60);
ok("All never limits a recording", Object.keys(api.historyWindow(0, { last_at: T })).length === 0);
ok("historical export matches chart bounds", historyExportUrl("", "1", "csv", archiveWindow).includes(`since=${T - 900}&until=${T}`));

const chunkRecording = { first_at: T, last_at: T + 2970 };
ok("partial first chunks are reachable", api.historyChunkCount(15, chunkRecording) === 4);
const preceding = api.historyWindow(15, chunkRecording, 1);
ok("earlier chunks are contiguous", preceding.until === T + 2070 && preceding.since === T + 1170);
const earliest = api.historyWindow(15, chunkRecording, 999);
ok("navigation stops at the first stored sample", earliest.since === T && earliest.until === T + 270);
ok("wide ranges contain just one chunk", api.historyChunkCount(60, chunkRecording) === 1);
ok("All ignores chunk offsets", Object.keys(api.historyWindow(0, chunkRecording, 3)).length === 0);

ok("a historical chunk is not described as the entire run", historyCaption({started_at:T, points:[{t:T+900,v:3},{t:T+1800,v:4}]}, {live:false, windowed:true}).includes("Selected window") && !historyCaption({started_at:T, points:[{t:T+900,v:3},{t:T+1800,v:4}]}, {live:false, windowed:true}).includes("run"));

// Local calendar boundaries, including a short range across New Year's Eve.
const dec31 = new Date(2025, 11, 31, 23, 55).getTime() / 1000;
const midnightPoints = [{t: dec31, v: 2}, {t: dec31 + 600, v: 3}];
const datedSvg = historySvg(midnightPoints, dec31, ["v"], null, {width:360});
ok("crossing midnight adds date labels even within fifteen minutes", (datedSvg.match(/class="ha ha-date"/g) || []).length === 2);
ok("cross-year axes identify both years", datedSvg.includes("2025") && datedSvg.includes("2026"));
ok("date labels reserve their own row", historyModel(midnightPoints).pad.b > historyModel(real).pad.b);
const sameDayPoints = [{t: dec31 - 3600, v:2}, {t: dec31 - 1800, v:3}];
ok("same-day axes stay compact", !historySvg(sameDayPoints).includes("ha-date"));
ok("full timestamps include the local date and clock", api.timestampAt(dec31, true) === `${api.dateAt(dec31)} · ${api.clockAt(dec31, true)}`);

const scheduledDays = [{t:T,v:3,st:1}, {t:T+30,v:4}, {t:T+86400,v:20}, {t:T+172800,st:1,v:25}];
ok("unmarked audience samples do not end a multi-day wait", wentLiveAt(scheduledDays) === null);
ok("actual live status ends the wait", wentLiveAt([...scheduledDays, {t:T+173000,v:30,st:2}]) === T+173000);
ok("old saved recordings use actual start evidence", wentLiveAt([...scheduledDays, {t:T+173000,v:30,s:T+172900,r:5}]) === T+172900);
ok("a scheduled future timestamp is not live evidence", wentLiveAt([...scheduledDays, {t:T+173000,s:T+190000}]) === null);
ok("recording an upcoming broadcast is not live", api.recordingBadge({recording:true,tracked:true,livestream_status:1}) === "upcoming");
ok("a recording without state is not assumed live", api.recordingBadge({recording:true}) === "recording");
ok("a confirmed active broadcast is live", api.recordingBadge({recording:true,livestream_status:2}) === "live");
ok("fresh waiting samples do not make a series live", !seriesIsLive({last_at:T,tracked:true,points:[{t:T,st:1}]}, T));

const liveBounds = api.liveHistoryBounds({first_at:T,last_at:T+3000,live_started_at:T+1800,live_ended_at:T+2700});
ok("live-only bounds exclude waiting and confirmed ended time", liveBounds.first_at === T+1800 && liveBounds.last_at === T+2700);
ok("unknown broadcast start cannot enable live-only filtering", api.liveHistoryBounds({first_at:T,last_at:T+3000,waiting:true}) === null);
ok("legacy actual start times support live-only filtering", api.liveHistoryBounds({first_at:T,last_at:T+3000,started_at:T+1800}).first_at === T+1800);
ok("live-only ranges never invent samples before recording began", api.liveHistoryBounds({first_at:T,last_at:T+3000,live_started_at:T-3000}).first_at === T);

process.exit(fails ? 1 : 0);
