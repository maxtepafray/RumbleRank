#!/usr/bin/env node
// Browser integration checks against saved-recording fixtures only.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const web=path.join(__dirname,'../rumble_rank/web');
const T=Math.floor(Date.now()/1000)-86400;
function fixture(id, start, title) {
  const points=Array.from({length:30},(_,i)=>({t:start+i*30,st:i===0?2:undefined,v:100+i*5,l:10+i,m:i%9,r:30-i}));
  return {video_id:id,stream:{title},points,started_at:start,livestream_status:0,persisted:true,
    report:{alignment_at:start,alignment_basis:'live_start',samples:30,total_samples:30,observed_seconds:870,viewer_coverage_seconds:870,
      peak_viewers:245,average_viewers:170,best_rank:1,likes_change:29,peak_chat_per_minute:8,peak_chat_at:start+240,peak_viewers_at:start+870,max_gap_seconds:90}};
}
const series={'1':fixture('1',T,'First broadcast'),'2':fixture('2',T+3600,'Second broadcast')};
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.CHROMIUM_PATH});
 try {
  const page=await browser.newPage({viewport:{width:1100,height:900}}), errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  let failComparison=false;
  await page.route('**/*',async route=>{
   const url=new URL(route.request().url());
   if(url.pathname==='/api/history') {
    if(failComparison && url.searchParams.get('points')==='0') return route.fulfill({status:500,json:{error:'failed'}});
    return route.fulfill({json:series[url.searchParams.get('video_id')||'1']});
   }
   if(url.pathname==='/api/histories') return route.fulfill({json:{persisted:true,streams:Object.values(series).map(s=>({video_id:s.video_id,title:s.stream.title,first_at:s.started_at,last_at:s.started_at+870,livestream_status:0}))}});
   if(url.pathname==='/api/latest') return route.fulfill({status:404,json:{error:'none'}});
   if(url.pathname.startsWith('/api/')) return route.fulfill({json:{}});
   const file=path.join(web,url.pathname==='/'?'index.html':url.pathname);
   if(fs.existsSync(file)&&fs.statSync(file).isFile()) return route.fulfill({path:file});
   return route.fulfill({status:404,body:''});
  });
  await page.goto('http://127.0.0.1:8765');
  await page.locator('[data-mode="recordings"]').click();
  await page.locator('[data-recording="1"]').click();
  const report=page.locator('[data-rr="reportWrap"]');
  await report.waitFor({state:'visible'});
  await report.locator('summary').click();
  assert.match(await report.innerText(),/Average viewers/i);
  assert.match(await report.innerText(),/Whole saved recording/);
  const download=page.waitForEvent('download');
  await page.locator('[data-rr="reportDownload"]').click();
  const saved=await download;
  assert.equal(JSON.parse(fs.readFileSync(await saved.path(),'utf8')).report.peak_viewers,245);
  const compare=page.locator('[data-rr="comparisonWrap"]');
  await compare.locator('summary').click();
  await page.locator('[data-rr="compareRun"]').click();
  await page.locator('.comparison-chart svg').waitFor();
  assert.equal(await page.locator('.comparison-chart polyline').count(),2);
  await page.locator('[data-compare-scrub]').fill('120');
  assert.match(await page.locator('[data-compare-reading]').innerText(),/120/);
  await page.setViewportSize({width:390,height:844});
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'no mobile page overflow');
  await compare.screenshot({path:'/tmp/rr-comparison-mobile.png'});
  await page.locator('[data-rr="compareSecond"]').selectOption('1');
  await page.locator('[data-rr="compareRun"]').click();
  assert.match(await page.locator('[data-rr="compareStatus"]').innerText(),/different recordings/);
  await page.locator('[data-rr="compareSecond"]').selectOption('2');
  failComparison=true;
  await page.locator('[data-rr="compareRun"]').click();
  await page.waitForFunction(()=>document.querySelector('[data-rr="compareStatus"]').textContent.includes('Could not load'));
  assert.deepEqual(errors,[]);
  console.log('PASS reports/downloads, comparisons/alignment controls, error handling, and mobile layout');
 } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
