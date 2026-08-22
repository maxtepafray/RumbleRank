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
const { historySvg, historyModel, nearestIndex, axisTicks } = g.RumbleRank;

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
ok("draws the viewer line", (svg.match(/hv-line/g) || []).length === 1);
ok("fills under it", svg.includes("hv-fill"));
ok("marks each rank point", (svg.match(/hr-dot/g) || []).length === 2, svg.match(/hr-dot/g));
ok("joins the rank points", svg.includes("hr-line"));
ok("one hover catcher over the plot", (svg.match(/hcatch/g) || []).length === 1);
ok("a guide and two markers to move", svg.includes("hguide") && svg.includes("hmark-v") && svg.includes("hmark-r"));
ok("no native title tooltips left to double up", !svg.includes("<title>"));
ok("labels the best rank at the top", svg.includes("#1"));

// --- readable increments ----------------------------------------------------

ok("gridlines are labelled", (svg.match(/class="ha ha-l"/g) || []).length >= 4, svg.match(/class="ha ha-l"/g));
ok("time axis is labelled across", (svg.match(/class="hg hg-t"/g) || []).length === 5);
ok("steps land on round numbers", axisTicks(1802, 4).join(",") === "0,500,1000,1500,2000", axisTicks(1802, 4));
ok("...for small streams too", axisTicks(7, 4).join(",") === "0,2,4,6,8", axisTicks(7, 4));
ok("...and for a single viewer", axisTicks(1, 4).join(",") === "0,0.25,0.5,0.75,1", axisTicks(1, 4));
ok("the ceiling is a gridline, so the line never touches the top", historyModel(real).vTop === 2000, historyModel(real).vTop);
ok("no NaN coordinates", !/NaN/.test(svg));

// x positions must be monotonic across the viewer line
const pts = svg.match(/class="hv-line" points="([^"]+)"/)[1].split(" ").map((p) => Number(p.split(",")[0]));
ok("time runs left to right", pts.every((x, i) => i === 0 || x >= pts[i - 1]), pts);

// rank is inverted: #1 must sit higher (smaller y) than #2
const dots = [...svg.matchAll(/hr-dot" cx="([\d.]+)" cy="([\d.]+)"/g)].map((m) => Number(m[2]));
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
ok("a series with no rank still draws", noRank.includes("hv-line") && !noRank.includes("hr-dot"));

const oneRank = historySvg([
  { t: T, v: 5, r: 3 },
  { t: T + 30, v: 9 },
]);
ok("a single rank point draws a dot but no line", oneRank.includes("hr-dot") && !oneRank.includes("hr-line"));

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
ok("points missing viewers are skipped, not zeroed", !/NaN/.test(gappy) && gappy.includes("hr-dot"));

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
