#!/usr/bin/env node
/* Exercise full and quick ranks against changing counts, without live requests. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const source = fs.readFileSync(require('node:path').join(__dirname, '../rumble_rank/web/app.js'), 'utf8');
const url = 'https://rumble.com/v123-test.html';
const page = likes => `<h1 class="h1">Test</h1><script>video_id: 42</script>
<span data-js="rumbles_up_votes">${likes}</span>
<a href="/category/news" class="video-category-tag primary">News</a>`;

async function scenario(overlay) {
  let likes = 10, fail = false;
  const requests = [];
  const location = { hostname: overlay ? 'rumble.com' : '127.0.0.1', protocol: 'https:', href: url };
  const window = { location };
  const document = { readyState: "loading", addEventListener: () => {}, getElementById: () => null, documentElement: { outerHTML: page(10) } };
  const fetch = async (target, options) => {
    const actual = target.startsWith('/proxy?') ? new URL('http://localhost' + target).searchParams.get('url') : target;
    requests.push({ actual, options });
    if (actual.startsWith('https://rumble.com/v123') && fail) throw new Error('stream unavailable');
    let text = '';
    if (actual.startsWith('https://rumble.com/v123')) text = page(likes);
    if (actual.includes('/category/news')) text = `<rum-videos-grid collection="category.videos"><script type="application/json">${JSON.stringify({items: [
      {id:42,live:true,url,title:'Test',watching_now:100,rumble_votes:{num_votes_up:10}},
      {id:43,live:true,url:'https://rumble.com/v124-other.html',title:'Other',watching_now:200,rumble_votes:{num_votes_up:20}},
    ]})}</script>`;
    return {ok:true,status:200,url:actual,headers:{get:()=>null},text:async()=>text,
      json:async()=>({data:{video_id:42,num_watching_now:100,livestream_status:2}})};
  };
  new Function('window','location','document','fetch',source)(window,location,document,fetch);
  const api = window.RumbleRank;
  const first = await api.rankUrl(url);
  assert.equal(first.stream.likes,10);
  assert.equal(first.category_ranks[0].like_rank,2);
  const catalogs = requests.filter(r=>r.actual.includes('/category/')).length;
  likes = 30;
  const refreshed = await api.rankUrl(url,{quick:true,details:first.stream,pageHtml:page(10)});
  assert.equal(refreshed.stream.likes,30,'quick refresh fetches new likes');
  assert.equal(first.stream.likes,10,'previous snapshot remains unchanged');
  assert.equal(refreshed.category_ranks[0].like_rank,1,'like rank uses fresh count');
  assert.equal(requests.filter(r=>r.actual.includes('/category/')).length,catalogs,'catalog remains cached');
  likes = 0;
  assert.equal((await api.rankUrl(url,{quick:true,details:refreshed.stream})).stream.likes,0,'zero is a valid fresh count');
  fail = true;
  await assert.rejects(api.rankUrl(url,{quick:true,details:refreshed.stream}),/stream unavailable/,'failed refresh must not present old likes as new');
  assert(requests.every(r=>r.options.cache === 'no-store'),'network fetches bypass browser HTTP cache');
  console.log(`PASS ${overlay ? 'Rumble overlay' : 'local app'}: fresh likes, rankings, zero, errors, and cached catalogs`);
}
(async()=>{ await scenario(false); await scenario(true); })().catch(error=>{console.error(error);process.exitCode=1;});
