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
const { historySvg, historyModel, nearestIndex, axisTicks, elapsedLabel, availableMetrics } =
  g.RumbleRank;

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
ok("offers every metric the series carries", keys.join(",") === "v,r,c,e,m,l,cr:news", keys);
ok("offers nothing the series lacks", availableMetrics([{ t: T, v: 1 }]).map((m) => m.key).join(",") === "v");

const three = historySvg(rich, null, ["v", "c", "e"]);
ok("draws one line per chosen metric", (three.match(/hs-line/g) || []).length === 3, three.match(/hs-line/g));
ok("leaves out what was not chosen", !three.includes("#7cc4ff"), "rank colour present");
ok("legend names the chosen metrics", three.includes("Chatters") && three.includes("Engagement"));
ok("legend says the shared side keeps separate scales", three.includes("each line keeps its own scale"));
// --- sides, and a number for every metric ------------------------------------

const mixed = historyModel(rich, ["v", "c", "r", "cr:news"]);
ok("counts go left", mixed.lines.filter((l) => l.side === "left").map((l) => l.meta.key).join(",") === "v,c");
ok("ranks go right", mixed.lines.filter((l) => l.side === "right").map((l) => l.meta.key).join(",") === "r,cr:news");
ok("every drawn metric gets numbers", new Set(mixed.axisLabels.map((l) => l.color)).size === 4,
   mixed.axisLabels.map((l) => l.text + l.color));
ok("numbers carry their series' colour", mixed.axisLabels.every((l) => /^#[0-9a-f]{6}$/i.test(l.color)));
ok("a metric sharing a side is not called solo", mixed.lines.every((l) => !l.solo));

const soloBoth = historyModel(rich, ["v", "r"]);
ok("one per side keeps the full labelled axes", soloBoth.lines.every((l) => l.solo));

// A rank that never moved must not read as the best it could possibly be.
const stuck = historyModel([{ t: T, r: 4 }, { t: T + 30, r: 4 }, { t: T + 60, r: 4 }], ["r"]);
ok("a flat series is centred, not pinned", Math.abs(stuck.lines[0].y(4) - (stuck.pad.t + stuck.plotH / 2)) < 0.01,
   stuck.lines[0].y(4));
ok("...and still gets its number", stuck.axisLabels.map((l) => l.text).join(",") === "#4", stuck.axisLabels);

// Category ranks are named from the payload when it knows the label.
const named = historySvg(rich, null, ["cr:news"], { news: "News" });
ok("category ranks use the label, not the slug", named.includes("News rank") && !named.includes("news rank"));
ok("...falling back to the slug", historySvg(rich, null, ["cr:news"]).includes("news rank"));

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

const catOnly = historyModel(rich, ["cr:news"]);
ok("a category rank is invertible like the global one", catOnly.lines[0].meta.invert === true);
ok("category ranks draw", historySvg(rich, null, ["cr:news"]).includes("hs-dot"));

const flatChat = historyModel([{ t: T, c: 5 }, { t: T + 30, c: 5 }], ["c", "m"]);
ok("a flat overlay does not divide by zero", !Number.isNaN(flatChat.lines[0].y(5)));
ok("a chosen metric the series lacks is simply absent", flatChat.lines.length === 1,
   flatChat.lines.map((l) => l.meta.key));
ok("an empty choice falls back to the default pair", historyModel(rich, []).lines.map((l) => l.meta.key).join(",") === "v,r");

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

process.exit(fails ? 1 : 0);
