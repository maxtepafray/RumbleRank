#!/usr/bin/env node
// Optional browser regression test. Requires Playwright on NODE_PATH and a
// Chromium installation (or CHROMIUM_PATH). All API responses are fixtures.
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');
const assert = require('assert/strict');
const web = path.join(__dirname, '../rumble_rank/web');
const T = Math.floor(Date.now() / 1000) - 3 * 86400;
const points = Array.from({ length: 100 }, (_, i) => ({
  t: T + i * 30, v: Math.round(180 + Math.sin(i / 9) * 40 + i), m: Math.round(8 + i / 5),
  c: 20 + i % 10, e: 8 + i % 3, ...(i % 10 === 0 ? { r: 40 - i / 10, n: 800,
    cr: { gaming: 12 - i / 10 }, cp: 'gaming', cats: ['gaming'] } : {}),
}));
const history = { video_id: '1', started_at: T, persisted: true, sample_seconds: 30, points };
const upcoming = { video_id: '2', persisted: true, livestream_status: 1, points: [
  {t:T, v:3, st:1}, {t:T+30,v:5}, {t:T+86400, v:12,st:1}, {t:T+86430,v:15},
] };
const catalog = Array.from({ length: 80 }, (_, i) => ({ video_id: i + 1, watching_now: i === 0 ? 250 : i % 8, title: `Stream ${i}`, url: 'https://rumble.com/v1-demo.html' }));
const payload = { stream: { video_id: 1, title: 'Graph preview', url: 'https://rumble.com/v1-demo.html', channel_name: 'Demo channel' },
  viewers: 250, rank: 1, catalog_size: 80, found_in_catalog: true, top_percent: 1.25,
  catalog, neighbors: [], category_ranks: [], fetched_at: T + 2700 };
const climate = { persisted: true, points: points.map((p, i) => ({ t: p.t, n: 800 + i, v: 40000 + i * 100, w: 400, md: 1, p9: 60, mx: 12000, av: 50, b: [400, 0, 200, 200] })),
  buckets: [{ min: 0, max: 0 }, { min: 1, max: 2 }, { min: 3, max: 10 }, { min: 11, max: null }] };
(async () => {
  const browser = await chromium.launch({ headless: true, ...(process.env.CHROMIUM_PATH ? { executablePath: process.env.CHROMIUM_PATH } : {}) });
  try {
    const page = await browser.newPage({ viewport: { width: 1200, height: 900 } });
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    let holdNextHistory = null;
    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      const api = { '/api/latest': payload, '/api/health': {}, '/api/version': { version: 'test', build: 'graph-preview' },
        '/api/history': history, '/api/histories': { streams: [{ video_id: '1', title: 'Graph preview', first_at: T, last_at: T + 2970, live_started_at: T + 1800 }, {video_id:'2', title:'Scheduled broadcast', first_at:T, last_at:T+86430, recording:true, livestream_status:1, waiting:true}] },
        '/api/climate': climate, '/api/chat': {}, '/api/channels': { channels: [] } };
      if (url.pathname === '/api/history') {
        const minutes = Number(url.searchParams.get('minutes'));
        const since = Number(url.searchParams.get('since')) || (minutes ? Date.now() / 1000 - minutes * 60 : 0);
        const until = Number(url.searchParams.get('until')) || Infinity;
        const selectedHistory = url.searchParams.get('video_id') === '2' ? upcoming : history;
        const response = { ...selectedHistory, points: selectedHistory.points.filter(p => p.t >= since && p.t <= until) };
        if (holdNextHistory) {
          const hold = holdNextHistory;
          holdNextHistory = null;
          hold.started();
          await hold.released;
        }
        return route.fulfill({ json: response });
      }
      if (url.pathname in api) return route.fulfill({ json: api[url.pathname] });
      if (url.pathname === '/service.php' || url.pathname === '/proxy') return route.fulfill({ json: { data: { video_id: 1, livestream_status: 2, num_watching_now: 250 } } });
      const file = path.join(web, url.pathname === '/' ? 'index.html' : url.pathname);
      if (fs.existsSync(file) && fs.statSync(file).isFile()) return route.fulfill({ path: file });
      return route.fulfill({ status: 404, body: '' });
    });
    await page.goto('http://127.0.0.1:8765/');
    const chart = page.locator('[data-rr="historyChart"]');
    await chart.locator('.history-panel').nth(2).waitFor();
    assert.equal(await chart.locator('.history-panel').count(), 3);
    assert.equal(await page.locator('[data-rr="charts"] .chart-col').count(), 8);
    assert.equal(await page.locator('[data-rr="charts"] .chart-col').last().locator('.chart-bar').evaluate(el => el.style.height), '0px');
    await page.locator('[data-rr="distributionDetail"]').check();
    assert.equal(await page.locator('[data-rr="charts"] .chart-col').count(), 20);
    const svg = chart.locator('svg').first();
    await svg.focus();
    await svg.press('Home');
    await svg.press('ArrowRight');
    assert.equal(await chart.locator('.hguide:not([hidden])').count(), 3);
    assert.match(await chart.locator('.htip').nth(1).innerText(), /last measured/);
    await svg.press('Escape');
    assert.equal(await chart.locator('.htip:not([hidden])').count(), 0);
    await page.locator('[data-preset="audience"]').click();
    assert.equal(await chart.locator('.history-panel').count(), 1);
    await page.locator('[data-preset="rankings"]').click();
    assert.equal(await chart.locator('.history-panel').count(), 1);
    assert.match(await chart.innerText(), /Linear rank scale/);
    await page.locator('[data-preset="overview"]').click();
    if (process.env.GRAPH_SCREENSHOTS) await chart.screenshot({ path: path.join(process.env.GRAPH_SCREENSHOTS, 'timeline-desktop.png') });
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForFunction(() => Number(document.querySelector('[data-rr="historyChart"] svg').getAttribute('viewBox').split(' ')[2]) < 500);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'mobile page does not overflow');
    if (process.env.GRAPH_SCREENSHOTS) await chart.screenshot({ path: path.join(process.env.GRAPH_SCREENSHOTS, 'timeline-mobile.png') });
    await page.locator('[data-mode="recordings"]').click();
    const scheduledRow = page.locator('[data-recording="2"]');
    await scheduledRow.waitFor();
    assert.equal(await scheduledRow.locator('.edition').innerText(), 'upcoming');
    await scheduledRow.click();
    await page.waitForFunction(() => document.querySelector('[data-rr="historyTitle"]').textContent.includes('Upcoming'));
    assert(!await chart.locator('.hswitch-label').filter({hasText:'went live'}).count(), 'audience samples never create a premature start marker');
    assert(!(await page.locator('[data-rr="historyNote"]').innerText()).includes('running'));
    await page.locator('[data-recording="1"]').click();
    await chart.locator('svg').first().waitFor({ state: 'visible' });
    assert(await chart.isVisible(), 'recording chart stays visible outside hidden rank result');
    // A recording from three days ago: ranges must be relative to its end.
    const selectRange = async minutes => {
      const response = page.waitForResponse(r => new URL(r.url()).pathname === '/api/history');
      await page.locator(`[data-rr="historyRange"] [data-minutes="${minutes}"]`).click();
      await response;
      await chart.locator('svg').first().waitFor();
    };
    await chart.locator('svg').first().focus();
    await selectRange(15);
    await page.waitForFunction(() => document.querySelector('[data-rr="historyNote"]').textContent.includes('Final 15m'));
    const exported = new URL(await page.locator('[data-rr="exportView"]').getAttribute('href'), page.url());
    assert.equal(Number(exported.searchParams.get('since')), T + 2970 - 900);
    assert.equal(Number(exported.searchParams.get('until')), T + 2970);
    assert(!exported.searchParams.has('minutes'), 'historical export must use fixed bounds');
    const fifteenMinuteLine = await chart.locator('.hs-line').first().getAttribute('points');
    assert.equal(fifteenMinuteLine.split(' ').length, 31, '15m includes exactly the last 31 half-minute samples');
    const selectChunk = async action => {
      const response = page.waitForResponse(r => new URL(r.url()).pathname === '/api/history');
      await action();
      await response;
      await chart.locator('svg').first().waitFor();
    };
    assert.match(await page.locator('[data-rr="historyChunkLabel"]').innerText(), /Chunk 4 of 4/);
    assert.equal(await page.locator('[data-rr="historyChunkTicks"] button').count(), 4, 'every slider position has a labeled tick');
    assert(await page.locator('[data-rr="historyChunkTicks"] button').first().getAttribute('title'));
    assert(await page.locator('[data-rr="historyNext"]').isDisabled());
    await selectChunk(() => page.locator('[data-rr="historyPrevious"]').click());
    assert.match(await page.locator('[data-rr="historyChunkLabel"]').innerText(), /Chunk 3 of 4/);
    const earlierExport = new URL(await page.locator('[data-rr="exportView"]').getAttribute('href'), page.url());
    assert.equal(Number(earlierExport.searchParams.get('until')), T + 2070);
    assert.equal(Number(earlierExport.searchParams.get('since')), T + 1170);
    await selectChunk(() => page.locator('[data-rr="historyChunkSlider"]').press('Home'));
    assert.match(await page.locator('[data-rr="historyChunkLabel"]').innerText(), /Chunk 1 of 4/);
    assert(await page.locator('[data-rr="historyPrevious"]').isDisabled());
    assert.equal((await chart.locator('.hs-line').first().getAttribute('points')).split(' ').length, 10);
    await selectChunk(() => page.locator('[data-rr="historyNext"]').click());
    assert.match(await page.locator('[data-rr="historyChunkLabel"]').innerText(), /Chunk 2 of 4/);
    if (process.env.GRAPH_SCREENSHOTS) await page.locator('[data-rr="historyWrap"]').screenshot({ path: path.join(process.env.GRAPH_SCREENSHOTS, 'recording-chunks.png') });
    await selectChunk(() => page.locator('[data-rr="historyLatest"]').click());
    assert.match(await page.locator('[data-rr="historyChunkLabel"]').innerText(), /Chunk 4 of 4/);
    await selectRange(60);
    assert.equal((await chart.locator('.hs-line').first().getAttribute('points')).split(' ').length, 100);
    // Force the earlier request to finish after the newer selection.
    let release, started;
    const began = new Promise(resolve => { started = resolve; });
    holdNextHistory = { started, released: new Promise(resolve => { release = resolve; }) };
    await page.locator('[data-minutes="15"]').click();
    await began;
    await selectRange(60);
    release();
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.equal((await chart.locator('.hs-line').first().getAttribute('points')).split(' ').length, 100, 'late range response cannot overwrite newer data');
    assert.match(await page.locator('[data-rr="historyNote"]').innerText(), /Final 1h/);
    await selectRange(0);
    assert(await page.locator('[data-rr="historyChunkPicker"]').isHidden());
    assert(await page.locator('[data-rr="historyLiveOnly"]').isVisible(), 'live-only toggle remains available in All');
    await selectChunk(() => page.locator('[data-rr="historyLiveOnly"]').check());
    assert.equal((await chart.locator('.hs-line').first().getAttribute('points')).split(' ').length, 40, 'All live time excludes pre-stream samples');
    assert(await page.locator('[data-rr="exportView"]').evaluate(el => !el.hidden));
    const liveExport = new URL(await page.locator('[data-rr="exportView"]').getAttribute('href'), page.url());
    assert.equal(Number(liveExport.searchParams.get('since')), T + 1800);
    await selectRange(15);
    assert.equal(await page.locator('[data-rr="historyChunkTicks"] button').count(), 2, 'live-only slider has only live chunks');
    await selectChunk(() => page.locator('[data-rr="historyChunkTicks"] [data-chunk-offset="1"]').click());
    assert.equal((await chart.locator('.hs-line').first().getAttribute('points')).split(' ').length, 10, 'earliest live chunk starts at confirmed live time');
    assert(await page.locator('[data-rr="historyPrevious"]').isDisabled());
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'tick rail scrolls without overflowing the mobile page');
    if (process.env.GRAPH_SCREENSHOTS) await page.locator('[data-rr="historyNavigation"]').screenshot({path:path.join(process.env.GRAPH_SCREENSHOTS,'live-only-slider.png')});
    await selectChunk(() => page.locator('[data-rr="historyLiveOnly"]').uncheck());
    assert.equal(await page.locator('[data-rr="historyChunkTicks"] button').count(), 4);
    await selectRange(0);

    await page.locator('[data-mode="climate"]').click();
    const weather = page.locator('[data-rr="climateChart"]');
    await weather.locator('svg').nth(1).waitFor();
    await weather.locator('svg').first().focus();
    await weather.locator('svg').first().press('Home');
    assert.equal(await weather.locator('.htip:not([hidden])').count(), 2);
    assert.match(await weather.innerText(), /40,000/);
    await page.locator('[data-mode="rank"]').click();
    await chart.locator('svg').first().waitFor({ state: 'visible' });
    await page.goto("http://127.0.0.1:8765/?history=1");
    await chart.locator("svg").first().waitFor({ state: "visible" });
    assert(await chart.isVisible(), "direct recording links remain visible");
    history.points = Array.from({length: 73}, (_, i) => ({ t: T + i * 3600, v: 100 + i,
      ...(i % 24 === 0 ? {r: 40 - i / 24} : {}) }));
    await selectRange(0);
    assert(await chart.locator('.ha-date').count() > 0, 'multi-day timelines label dates');
    await chart.locator('svg').first().focus();
    await chart.locator('svg').first().press('Home');
    const expectedDate = await page.evaluate(t => window.RumbleRank.dateAt(t), T);
    assert((await chart.locator('.htip-time').first().innerText()).includes(expectedDate));
    await chart.locator('svg').first().press('ArrowRight');
    assert((await chart.locator('.htip').nth(1).innerText()).includes(expectedDate), 'sparse reading dates identify the measurement day');
    if (process.env.GRAPH_SCREENSHOTS) await chart.screenshot({path:path.join(process.env.GRAPH_SCREENSHOTS, 'multi-day-dates.png')});
    await chart.locator('svg').first().press('Escape');
    climate.points = history.points.map(p => ({t:p.t, n:p.v, v:p.v * 100}));
    await page.locator('[data-mode="climate"]').click();
    await weather.locator('.ha-date').first().waitFor();
    await weather.locator('svg').first().focus();
    await weather.locator('svg').first().press('Home');
    assert((await weather.locator('.htip-time').first().innerText()).includes(expectedDate));
    await page.locator('[data-mode="recordings"]').click();
    await chart.locator('svg').first().waitFor({state:'visible'});
    history.points = [];
    await page.locator('[data-rr="historyRange"] [data-minutes]').first().click();
    await page.waitForFunction(() => !document.querySelector('[data-rr="historyChart"] svg'));
    await page.setViewportSize({ width: 900, height: 800 });
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.equal(await chart.locator('svg').count(), 0, 'resize must not resurrect an old stream after an empty response');
    assert.match(await page.locator('[data-rr="historyNote"]').innerText(), /No samples in this time range/);
    assert(await page.locator('[data-rr="historyExport"]').isHidden());
    assert.deepEqual(errors, []);
    console.log('ok: desktop/mobile, presets, synchronized keyboard cursor, exact distributions, recordings, climate, and tab return');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
