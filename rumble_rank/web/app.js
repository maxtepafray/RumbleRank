/* Rumble Rank — rank a Rumble livestream among the streams that are live now.
 *
 * Runs entirely in the browser. Catalog HTML (/browse/live) has no CORS, so
 * ranking only works where this script can read rumble.com: the local app
 * (which proxies), an unpacked extension, or the bookmarklet injected on a
 * Rumble tab. embedJS + watching-now *do* allow CORS.
 *
 * https://github.com/maxtepafray/RumbleRank
 */
(function (global) {
  "use strict";

  const SCRIPT_URL =
    typeof document !== "undefined" &&
    document.currentScript &&
    document.currentScript.src
      ? document.currentScript.src
      : "";

  const VERSION = "0.9.2";

  const BASE = "https://rumble.com";
  const WATCHING_NOW = "https://wn0.rumble.com/service.php?name=video.watching-now";
  const EMBED_JS = "https://rumble.com/embedJS/u3/";
  const CATALOG_TTL_MS = 90_000;
  // Bump the version segment whenever the shape of a cached card changes.
  const CACHE_PREFIX = "rr:catalog:v1:";
  // Hard ceiling on a stored scan, even for a quick refresh that skips the TTL.
  const CACHE_MAX_AGE_MS = 30 * 60_000;
  const LOCAL_API = "http://127.0.0.1:8765";
  const NEIGHBOR_WINDOW = 6;
  const MAX_PAGES = 80;

  const PAGE_SLUG_RE =
    /^(?:https?:\/\/(?:www\.)?rumble\.com\/)?(v(?!ideos)[0-9a-z]+)(?:-[^/?#]*)?(?:\.html)?(?:[?#].*)?$/i;
  const EMBED_RE =
    /https?:\/\/(?:www\.)?rumble\.com\/embed\/(?:[0-9a-z]+\.)?(v?[0-9a-z]+)/i;

  /* Catalog caches. Scans are expensive (up to MAX_PAGES page fetches each), so
   * every scan is kept in memory *and* mirrored to localStorage — a reload, a
   * second tab, or the overlay on a Rumble page reuses the last scan instead of
   * walking the listing again. Entries carry the timestamp of the scan; callers
   * decide how fresh is fresh enough (CATALOG_TTL_MS for a real rank, any age
   * up to CACHE_MAX_AGE_MS for a quick viewer-only refresh). */
  const memCache = Object.create(null);
  let storeOff = false;

  function cacheArea() {
    if (storeOff) return null;
    try {
      return global.localStorage || null;
    } catch {
      storeOff = true;
      return null;
    }
  }

  function cacheDrop(key) {
    const area = cacheArea();
    if (!area) return;
    try {
      area.removeItem(CACHE_PREFIX + key);
    } catch {
      /* ignore */
    }
  }

  /** Drop expired entries, or every entry we own when `all` is set. */
  function cachePurge(all) {
    const area = cacheArea();
    if (!area) return;
    const now = Date.now();
    const doomed = [];
    try {
      for (let i = 0; i < area.length; i++) {
        const full = area.key(i);
        if (!full || full.indexOf(CACHE_PREFIX) !== 0) continue;
        if (all) {
          doomed.push(full);
          continue;
        }
        let at = 0;
        try {
          at = Number(JSON.parse(area.getItem(full)).at) || 0;
        } catch {
          at = 0;
        }
        if (!at || now - at > CACHE_MAX_AGE_MS) doomed.push(full);
      }
      for (const full of doomed) area.removeItem(full);
    } catch {
      /* a storage that throws mid-walk is a storage we stop trusting */
      storeOff = true;
    }
  }

  function cacheRead(key) {
    const area = cacheArea();
    if (!area) return null;
    let raw;
    try {
      raw = area.getItem(CACHE_PREFIX + key);
    } catch {
      return null;
    }
    if (!raw) return null;
    let entry = null;
    try {
      entry = JSON.parse(raw);
    } catch {
      entry = null;
    }
    const at = entry && Number(entry.at);
    if (!entry || !Array.isArray(entry.cards) || !at) {
      cacheDrop(key);
      return null;
    }
    if (Date.now() - at > CACHE_MAX_AGE_MS) {
      cacheDrop(key);
      return null;
    }
    return { at, cards: entry.cards };
  }

  function cacheWrite(key, cards, at) {
    const area = cacheArea();
    if (!area) return;
    const blob = JSON.stringify({ at, cards });
    try {
      area.setItem(CACHE_PREFIX + key, blob);
      return;
    } catch {
      /* out of quota — make room and try once more */
    }
    cachePurge(true);
    try {
      area.setItem(CACHE_PREFIX + key, blob);
    } catch {
      /* a catalog this big will never fit here; memory cache only from now on */
      storeOff = true;
    }
  }

  /** Newest entry for `key`, or null when there is none younger than `maxAgeMs`
   * (pass null to accept any entry inside CACHE_MAX_AGE_MS). */
  function cacheLookup(key, maxAgeMs) {
    let hit = memCache[key];
    if (!hit) {
      hit = cacheRead(key);
      if (hit) memCache[key] = hit;
    }
    if (!hit) return null;
    if (maxAgeMs != null && Date.now() - hit.at >= maxAgeMs) return null;
    return hit;
  }

  function cacheStash(key, cards) {
    const at = Date.now();
    const entry = { at, cards };
    memCache[key] = entry;
    cacheWrite(key, cards, at);
    return entry;
  }

  /** Forget every cached scan, in memory and on disk. */
  function clearCache() {
    for (const key of Object.keys(memCache)) delete memCache[key];
    cachePurge(true);
  }

  /** "· 42s old", for the progress line. Blank for a scan seconds fresh. */
  function cacheAge(entry) {
    const secs = Math.round((Date.now() - entry.at) / 1000);
    return secs >= 5 ? ` · ${secs}s old` : "";
  }

  function onRumble() {
    return (
      typeof location !== "undefined" &&
      /(^|\.)rumble\.com$/i.test(location.hostname)
    );
  }

  function asExtension() {
    return (
      typeof location !== "undefined" &&
      /^(chrome|moz|safari)-extension:$/.test(location.protocol)
    );
  }

  /* Two editions, told apart by where the code is running rather than by a
   * build flag: Full is the local app (it proxies Rumble, serves the JSON API
   * and holds the chat connection), Lite is the extension or the bookmarklet —
   * same ranking, no server-side features. */
  function edition() {
    return asLocalApp() ? "Full" : "Lite";
  }

  function isFull() {
    return asLocalApp();
  }

  function asLocalApp() {
    return (
      typeof location !== "undefined" &&
      (location.hostname === "127.0.0.1" || location.hostname === "localhost")
    );
  }

  function canReadCatalog() {
    return onRumble() || asExtension() || asLocalApp();
  }

  function localApiBase() {
    return asLocalApp() ? "" : LOCAL_API;
  }

  function proxiedUrl(url) {
    if (!asLocalApp()) return url;
    try {
      const host = new URL(url, BASE).hostname;
      if (!/(^|\.)rumble\.com$/i.test(host)) return url;
    } catch {
      return url;
    }
    return `/proxy?url=${encodeURIComponent(url)}`;
  }

  function unescapeHtml(text) {
    return String(text)
      .replace(/&#34;/g, '"')
      .replace(/&amp;/g, "&")
      .replace(/&lt;/g, "<")
      .replace(/&gt;/g, ">")
      .replace(/&quot;/g, '"')
      .replace(/&#39;/g, "'")
      .replace(/&nbsp;/g, " ");
  }

  function stripTags(text) {
    return unescapeHtml(String(text).replace(/<[^>]+>/g, "")).trim();
  }

  function absoluteUrl(path) {
    if (!path) return "";
    path = String(path).trim().replace(/^['"]|['"]$/g, "");
    if (path.startsWith("//")) return "https:" + path;
    if (path.startsWith("/")) return BASE + path.split("?")[0];
    return path.split("?")[0];
  }

  function parseHumanNumber(text) {
    if (text == null) return null;
    const raw = unescapeHtml(String(text))
      .trim()
      .replace(/,/g, "")
      .replace(/\u00a0/g, "")
      .replace(/\s/g, "");
    if (!raw) return null;
    const m = raw.match(/^([+-]?(?:\d+\.?\d*|\.\d+))([kmb])?$/i);
    if (!m) {
      const digits = raw.replace(/[^\d.]/g, "");
      return digits ? Math.round(Number(digits)) : null;
    }
    const scale = { "": 1, k: 1e3, m: 1e6, b: 1e9 }[(m[2] || "").toLowerCase()];
    return Math.round(parseFloat(m[1]) * scale);
  }

  function slugFromUrl(url) {
    const text = String(url || "").trim();
    let m = text.match(PAGE_SLUG_RE);
    if (!m && text.includes("/")) m = text.split("/").pop().match(PAGE_SLUG_RE);
    return m ? m[1].toLowerCase() : null;
  }

  async function fetchText(url) {
    const res = await fetch(proxiedUrl(url), { credentials: "omit" });
    if (res.status === 404) return { status: 404, url: res.url, text: "" };
    if (!res.ok) throw new Error(`HTTP ${res.status} for ${url}`);
    const finalUrl = res.headers.get("X-Final-Url") || res.url || url;
    return { status: res.status, url: finalUrl, text: await res.text() };
  }

  async function fetchJson(url) {
    const res = await fetch(proxiedUrl(url), { credentials: "omit" });
    if (!res.ok) throw new Error(`HTTP ${res.status} for ${url}`);
    return res.json();
  }

  async function watchingNow(videoId) {
    const payload = await fetchJson(`${WATCHING_NOW}&video_id=${Number(videoId)}`);
    const data = payload && payload.data;
    if (!data) {
      const msg =
        (payload && payload.errors && payload.errors[0] && payload.errors[0].message) ||
        "empty watching-now response";
      throw new Error(`watching-now failed: ${msg}`);
    }
    const status = data.livestream_status;
    return {
      video_id: Number(data.video_id || videoId),
      num_watching_now: Number(data.num_watching_now || data.viewer_count || 0),
      livestream_status: status,
      is_live: status === 2,
      status_label: { 0: "ended", 1: "waiting", 2: "live" }[status] || "unknown",
      streamed_on_ts: data.ls_streamed_on_ts || null,
    };
  }

  async function embedInfo(embedId) {
    const q = new URLSearchParams({ request: "video", ver: "2", v: embedId });
    return fetchJson(`${EMBED_JS}?${q}`);
  }

  function parseLiveCards(html) {
    const starts = [];
    const re = /class="videostream thumbnail__grid-{1,2}item"/g;
    let m;
    while ((m = re.exec(html))) starts.push(m.index);
    const cards = [];
    for (let i = 0; i < starts.length; i++) {
      const block = html.slice(starts[i], starts[i + 1] || html.length);
      if (!/videostream__status--live/.test(block)) continue;
      const vid = block.match(/data-video-id="(\d+)"/);
      const href = block.match(
        /class="(?:videostream__link|title__link)[^"]*"[^>]*href="([^"]+)"/i
      );
      if (!vid || !href) continue;
      const title = block.match(/class="thumbnail__title[^"]*"[^>]*title="([^"]*)"/i);
      const watching = block.match(/class="videostream__number">\s*([^<]+)/i);
      const channelHref = block.match(/class="channel__link[^"]*"[^>]*href="([^"]+)"/i);
      const channelTitle = block.match(/class="channel__name[^"]*"[^>]*title="([^"]*)"/i);
      const thumb = block.match(/class="thumbnail__image[^"]*"[^>]*src="([^"]+)"/i);
      const views = block.match(/data-views="(\d+)"/);
      const slug = slugFromUrl(href[1]) || "";
      cards.push({
        video_id: Number(vid[1]),
        slug,
        url: absoluteUrl(href[1]),
        title: title ? unescapeHtml(title[1]) : slug,
        watching_now: watching ? parseHumanNumber(watching[1]) || 0 : 0,
        channel_name: channelTitle ? unescapeHtml(channelTitle[1]) : "",
        channel_url: channelHref ? absoluteUrl(channelHref[1]) : "",
        thumbnail: thumb ? thumb[1] : "",
        lifetime_views: views ? Number(views[1]) : null,
        verified: /<title>Verified<\/title>/i.test(block),
      });
    }
    return cards;
  }

  function parseStreamPage(html, url) {
    let pageUrl = url.split("?")[0];
    let slug = slugFromUrl(pageUrl) || "";
    const canonical = html.match(/<link\s+rel=["']canonical["']\s+href=["']([^"']+)/i);
    if (canonical) {
      pageUrl = canonical[1];
      slug = slugFromUrl(pageUrl) || slug;
    }
    const videoId = html.match(/video_id:\s*(\d+)/);
    const embed = html.match(/rumble\.com\/embed\/(?:[0-9a-z]+\.)?([0-9a-z]+)/i);
    const title =
      html.match(/<h1 class="h1">\s*([\s\S]*?)\s*<\/h1>/i) ||
      html.match(/<meta\s+property=["']og:title["']\s+content=["']([^"']+)/i);
    const channelName = html.match(/class="media-heading-name[^"]*">\s*([\s\S]*?)\s*<\/div>/i);
    const channelHref = html.match(/class="media-by--a"[^>]*href="([^"]+)"/i);
    const followers = html.match(/class="media-heading-num-followers">\s*([^<]+)/i);
    const likes = html.match(/data-js="rumbles_up_votes">\s*([^<]+)/i);
    const dislikes = html.match(/data-js="rumbles_down_votes">\s*([^<]+)/i);
    const thumb = pickThumbnail(html);
    /* RumbleChat("https://web7.rumble.com/chat/api", "…", 443066798, …) — the
     * chat host and id the page's own chat widget uses. The id has matched
     * video_id on every stream seen, but it is passed separately, so read it
     * rather than assume. Args are newline-and-tab separated in the page. */
    const chat = html.match(
      /RumbleChat\(\s*["']([^"']+)["']\s*,\s*["'][^"']*["']\s*,\s*(\d+)/i
    );

    let primary = null;
    let primarySlug = null;
    let secondary = null;
    let secondarySlug = null;
    const tags = [];
    const catRe = /<a href=([^\s>]+) class="video-category-tag([^"]*)">\s*([^<]+)/gi;
    let cm;
    while ((cm = catRe.exec(html))) {
      const label = unescapeHtml(cm[3]).trim();
      const classes = cm[2];
      const slug = categorySlugFromHref(cm[1]);
      if (classes.includes("primary") && !primary) {
        primary = label;
        primarySlug = slug;
      } else if (classes.includes("secondary") && !secondary) {
        secondary = label;
        secondarySlug = slug;
      } else if (classes.includes("tag-tag")) tags.push(label);
    }

    return {
      url: pageUrl,
      slug,
      embed_id: embed ? embed[1] : null,
      video_id: videoId ? Number(videoId[1]) : null,
      title: title ? stripTags(title[1]) : slug,
      channel_name: channelName ? stripTags(channelName[1]) : "",
      channel_url: channelHref ? absoluteUrl(channelHref[1]) : "",
      thumbnail: thumb,
      followers: followers
        ? parseHumanNumber(followers[1].replace(/followers/i, ""))
        : null,
      likes: likes ? parseHumanNumber(likes[1]) : null,
      dislikes: dislikes ? parseHumanNumber(dislikes[1]) : null,
      chat_id: chat ? Number(chat[2]) : videoId ? Number(videoId[1]) : null,
      chat_api: chat ? chat[1] : null,
      primary_category: primary,
      primary_category_slug: primarySlug,
      secondary_category: secondary,
      secondary_category_slug: secondarySlug,
      tags,
    };
  }

  function metaContent(html, key) {
    const esc = key.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const patterns = [
      new RegExp(
        `<meta\\b[^>]*(?:property|name)=["']?${esc}["']?[^>]*\\bcontent=(["']?)([^"'\\s>]+)\\1`,
        "i"
      ),
      new RegExp(
        `<meta\\b[^>]*\\bcontent=(["'])([^"']+)\\1[^>]*(?:property|name)=["']?${esc}`,
        "i"
      ),
    ];
    for (const re of patterns) {
      const m = html.match(re);
      if (m) return unescapeHtml(m[2] || m[1] || "").trim();
    }
    return "";
  }

  function pickThumbnail(html) {
    const fromMeta =
      metaContent(html, "og:image") ||
      metaContent(html, "twitter:image") ||
      metaContent(html, "og:image:url");
    if (fromMeta) return fromMeta;
    const ld = html.match(/"thumbnailUrl"\s*:\s*"([^"]+)"/);
    if (ld) return ld[1].replace(/\\u0026/g, "&").replace(/\\\//g, "/");
    return "";
  }

  function categorySlugFromHref(href) {
    const clean = String(href || "").replace(/^['"]|['"]$/g, "");
    const m = clean.match(/\/category\/([^/?#]+)/i);
    return m ? decodeURIComponent(m[1]) : null;
  }

  function extractJsonObject(html, fromIndex) {
    const start = html.indexOf("{", fromIndex);
    if (start < 0) return null;
    let depth = 0;
    let inString = false;
    let escape = false;
    for (let i = start; i < html.length; i++) {
      const c = html[i];
      if (inString) {
        if (escape) escape = false;
        else if (c === "\\") escape = true;
        else if (c === '"') inString = false;
        continue;
      }
      if (c === '"') inString = true;
      else if (c === "{") depth += 1;
      else if (c === "}") {
        depth -= 1;
        if (depth === 0) {
          try {
            return JSON.parse(html.slice(start, i + 1));
          } catch {
            return null;
          }
        }
      }
    }
    return null;
  }

  function parseCategoryGrid(html) {
    const marker = html.search(/<rum-videos-grid\b[^>]*collection="category\.videos"/i);
    if (marker < 0) return [];
    const scriptAt = html.indexOf('<script type="application/json">', marker);
    if (scriptAt < 0) return [];
    const data = extractJsonObject(html, scriptAt);
    const items = (data && data.items) || [];
    const cards = [];
    for (const item of items) {
      const card = cardFromCategoryItem(item);
      if (card) cards.push(card);
    }
    return cards;
  }

  function cardFromCategoryItem(item) {
    if (!item || (item.object_type && item.object_type !== "video")) return null;
    const isLive = item.live === true || item.livestream_status === 2;
    if (!isLive) return null;
    const by = item.by || {};
    return {
      video_id: Number(item.id),
      slug: slugFromUrl(item.relative_url || item.url) || "",
      url: item.url || absoluteUrl(item.relative_url),
      title: item.title || "",
      watching_now: Number(item.watching_now || 0),
      channel_name: by.name || by.title || "",
      channel_url: by.url || "",
      thumbnail: item.thumb || "",
      lifetime_views: item.views != null ? Number(item.views) : null,
      likes:
        item.rumble_votes && item.rumble_votes.num_votes_up != null
          ? Number(item.rumble_votes.num_votes_up)
          : null,
      dislikes:
        item.rumble_votes && item.rumble_votes.num_votes_down != null
          ? Number(item.rumble_votes.num_votes_down)
          : null,
      verified: !!by.verified_badge,
    };
  }

  function detailsFromDocument(doc, url) {
    return parseStreamPage(doc.documentElement.outerHTML, url || location.href);
  }

  async function resolveUrl(raw, pageHtml) {
    const text = String(raw || "").trim();
    if (!text) throw new Error("Paste a Rumble livestream URL.");

    const embed = text.match(EMBED_RE);
    if (embed) {
      const info = await embedInfo(embed[1]);
      const path = info.l || "";
      const pageUrl = path ? absoluteUrl(path) : text;
      let details;
      try {
        details = await detailsFromPage(pageUrl, null);
      } catch {
        details = {
          url: pageUrl,
          slug: slugFromUrl(pageUrl) || "",
          embed_id: embed[1],
          video_id: info.vid ? Number(info.vid) : null,
          title: info.title ? unescapeHtml(String(info.title)) : embed[1],
          channel_name: (info.author && info.author.name) || "",
          channel_url: (info.author && info.author.url) || "",
          thumbnail: info.i || "",
          followers: null,
          likes: null,
          dislikes: null,
          primary_category: null,
          primary_category_slug: null,
          secondary_category: null,
          secondary_category_slug: null,
          tags: [],
        };
      }
      details.embed_id = embed[1];
      if (info.vid && !details.video_id) details.video_id = Number(info.vid);
      return details;
    }

    const slug = slugFromUrl(text);
    if (!slug) throw new Error("That does not look like a Rumble video or embed URL.");
    return detailsFromPage(`${BASE}/${slug}`, pageHtml);
  }

  async function detailsFromPage(url, pageHtml) {
    if (pageHtml) return parseStreamPage(pageHtml, url);
    if (
      onRumble() &&
      slugFromUrl(location.href) &&
      slugFromUrl(location.href) === slugFromUrl(url)
    ) {
      return detailsFromDocument(document, location.href);
    }
    const { status, url: finalUrl, text } = await fetchText(url);
    if (status === 404) throw new Error("Rumble returned 404 for that URL.");
    if (status !== 200) throw new Error(`Could not load the stream page (HTTP ${status}).`);
    return parseStreamPage(text, finalUrl || url);
  }

  function emitProgress(onProgress, info) {
    if (typeof onProgress === "function") onProgress(info);
  }

  async function listLivestreams(onProgress) {
    const pages = {};
    let hasNext = true;
    let page = 1;
    let found = 0;
    while (hasNext && page <= MAX_PAGES) {
      emitProgress(onProgress, {
        phase: "global",
        label: `Live catalog · page ${page}${found ? ` · ${found} streams` : ""}`,
        percent: Math.min(68, 14 + page * 2),
      });
      const url =
        page <= 1 ? `${BASE}/browse/live` : `${BASE}/browse/live?page=${page}`;
      let result;
      try {
        result = await fetchText(url);
      } catch (err) {
        if (page === 1) throw err;
        break;
      }
      if (result.status === 404) break;
      const cards = parseLiveCards(result.text);
      if (result.status === 200 && cards.length) {
        pages[page] = cards;
        found += cards.length;
        hasNext = /rel=["']?next["']?/i.test(result.text);
      } else {
        hasNext = false;
      }
      page += 1;
    }
    const ordered = [];
    const seen = new Set();
    for (let p = 1; p <= MAX_PAGES; p++) {
      for (const card of pages[p] || []) {
        if (seen.has(card.video_id)) continue;
        seen.add(card.video_id);
        ordered.push(card);
      }
    }
    return ordered;
  }

  async function getCatalog(force, onProgress) {
    const hit = force ? null : cacheLookup("catalog", CATALOG_TTL_MS);
    if (hit) {
      emitProgress(onProgress, {
        phase: "global",
        label: `Using cached live catalog · ${hit.cards.length} streams${cacheAge(hit)}`,
        percent: 68,
      });
      return hit.cards;
    }
    return cacheStash("catalog", await listLivestreams(onProgress)).cards;
  }

  async function listCategoryLivestreams(slug, label, onProgress) {
    const pages = {};
    let hasNext = true;
    let page = 1;
    let found = 0;
    const name = label || slug;
    while (hasNext && page <= MAX_PAGES) {
      emitProgress(onProgress, {
        phase: "category",
        label: `${name} · page ${page}${found ? ` · ${found} streams` : ""}`,
        percent: Math.min(90, 70 + page * 3),
      });
      const url =
        page <= 1
          ? `${BASE}/category/${encodeURIComponent(slug)}`
          : `${BASE}/category/${encodeURIComponent(slug)}?page=${page}`;
      let result;
      try {
        result = await fetchText(url);
      } catch (err) {
        if (page === 1) throw err;
        break;
      }
      if (result.status === 404) break;
      const cards = parseCategoryGrid(result.text);
      if (result.status === 200 && cards.length) {
        pages[page] = cards;
        found += cards.length;
        hasNext = /rel=["']?next["']?/i.test(result.text);
      } else {
        hasNext = false;
      }
      page += 1;
    }
    const ordered = [];
    const seen = new Set();
    for (let p = 1; p <= MAX_PAGES; p++) {
      for (const card of pages[p] || []) {
        if (seen.has(card.video_id)) continue;
        seen.add(card.video_id);
        ordered.push(card);
      }
    }
    ordered.sort((a, b) => b.watching_now - a.watching_now || a.video_id - b.video_id);
    return ordered;
  }

  async function listEditorPicksLivestreams(onProgress) {
    const pages = {};
    let empty = 0;
    let found = 0;
    for (let page = 1; page <= 12; page++) {
      emitProgress(onProgress, {
        phase: "picks",
        label: `Editor Picks · page ${page}${found ? ` · ${found} live` : ""}`,
        percent: Math.min(92, 88 + page),
      });
      const url =
        page <= 1 ? `${BASE}/editor-picks` : `${BASE}/editor-picks?page=${page}`;
      let result;
      try {
        result = await fetchText(url);
      } catch (err) {
        if (page === 1) throw err;
        break;
      }
      if (result.status === 404) break;
      const cards = parseLiveCards(result.text);
      if (result.status === 200 && cards.length) {
        pages[page] = cards;
        found += cards.length;
        empty = 0;
      } else {
        empty += 1;
        if (empty >= 2) break;
      }
      if (result.status === 200 && !/rel=["']?next["']?/i.test(result.text)) break;
    }
    const ordered = [];
    const seen = new Set();
    for (let p = 1; p <= 12; p++) {
      for (const card of pages[p] || []) {
        if (seen.has(card.video_id)) continue;
        seen.add(card.video_id);
        ordered.push(card);
      }
    }
    ordered.sort((a, b) => b.watching_now - a.watching_now || a.video_id - b.video_id);
    return ordered;
  }

  async function getEditorPicks(force, onProgress) {
    const hit = force ? null : cacheLookup("picks", CATALOG_TTL_MS);
    if (hit) {
      emitProgress(onProgress, {
        phase: "picks",
        label: `Using cached Editor Picks · ${hit.cards.length} live${cacheAge(hit)}`,
        percent: 92,
      });
      return hit.cards;
    }
    return cacheStash("picks", await listEditorPicksLivestreams(onProgress)).cards;
  }

  function compareToSet(details, catalog, watching) {
    const list = catalog || [];
    const mine =
      watching && watching.num_watching_now != null
        ? Number(watching.num_watching_now)
        : 0;
    const self = matchIndex(details, list);
    let beaten = 0;
    for (let i = 0; i < list.length; i++) {
      if (i === self) continue;
      if ((list[i].watching_now || 0) < mine) beaten += 1;
    }
    const others = self >= 0 ? list.length - 1 : list.length;
    return {
      listed: self >= 0,
      beaten,
      others,
      total_live: list.length,
      catalog: list,
      ranked: summarizeRank(details, list, watching, "editor-picks"),
    };
  }

  async function getCategoryCatalog(slug, force, label, onProgress) {
    const key = `cat:${slug}`;
    const hit = force ? null : cacheLookup(key, CATALOG_TTL_MS);
    if (hit) {
      emitProgress(onProgress, {
        phase: "category",
        label: `Using cached ${label || slug} catalog · ${hit.cards.length} streams${cacheAge(hit)}`,
        percent: 88,
      });
      return hit.cards;
    }
    return cacheStash(key, await listCategoryLivestreams(slug, label, onProgress)).cards;
  }

  function matchIndex(details, catalog) {
    for (let i = 0; i < catalog.length; i++) {
      const card = catalog[i];
      if (details.video_id && card.video_id === details.video_id) return i;
      if (details.slug && card.slug === details.slug) return i;
    }
    return -1;
  }

  function insertByViewers(catalog, details, viewers) {
    const card = {
      video_id: details.video_id || 0,
      slug: details.slug,
      url: details.url,
      title: details.title,
      watching_now: viewers,
      channel_name: details.channel_name,
      channel_url: details.channel_url,
      thumbnail: details.thumbnail,
    };
    let index = 0;
    while (index < catalog.length && catalog[index].watching_now > viewers) index += 1;
    catalog.splice(index, 0, card);
    return index;
  }

  function neighbors(catalog, index) {
    const start = Math.max(0, index - NEIGHBOR_WINDOW);
    const end = Math.min(catalog.length, index + NEIGHBOR_WINDOW + 1);
    const rows = [];
    for (let i = start; i < end; i++) {
      rows.push(Object.assign({ rank: i + 1, is_target: i === index }, catalog[i]));
    }
    return rows;
  }

  function summarizeRank(details, catalogIn, watching, sourceIfFound) {
    const catalog = catalogIn.slice();
    const exact =
      watching && watching.num_watching_now != null ? watching.num_watching_now : null;
    if (exact != null && details) {
      const hit = matchIndex(details, catalog);
      if (hit >= 0) {
        catalog[hit] = Object.assign({}, catalog[hit], { watching_now: exact });
        catalog.sort(
          (a, b) =>
            b.watching_now - a.watching_now || (a.video_id || 0) - (b.video_id || 0)
        );
      }
    }
    let index = matchIndex(details, catalog);
    const found = index >= 0;
    let rankSource = sourceIfFound;
    if (index < 0 && exact != null) {
      index = insertByViewers(catalog, details, exact);
      rankSource =
        watching && watching.is_live ? "estimated" : "estimated-offline";
    } else if (index < 0) {
      rankSource = watching && watching.is_live === false ? "not-live" : "not-in-catalog";
    }
    const rank = index >= 0 ? index + 1 : null;
    const catalogSize = catalog.length;
    const percentile =
      rank && catalogSize
        ? Math.round(10 * (100 * (1 - (rank - 1) / catalogSize))) / 10
        : null;
    const topPercent =
      rank && catalogSize ? Math.round(10000 * (rank / catalogSize)) / 100 : null;
    return {
      catalog,
      rank,
      catalog_size: catalogSize,
      found_in_catalog: found,
      estimated: !found && rank != null,
      rank_source: rankSource,
      percentile,
      top_percent: topPercent,
      ahead: rank ? rank - 1 : null,
      behind: rank ? catalogSize - rank : null,
      neighbors: index >= 0 ? neighbors(catalog, index) : [],
    };
  }

  async function rankUrl(url, opts) {
    opts = opts || {};
    const p = opts.onProgress;
    if (opts.quick) {
      emitProgress(p, { phase: "watching", label: "Refreshing viewers…", percent: 40 });
    } else {
      emitProgress(p, { phase: "stream", label: "Loading stream…", percent: 6 });
    }
    const details =
      opts.details && opts.quick
        ? opts.details
        : await resolveUrl(url, opts.pageHtml || null);
    const refresh = !!opts.refresh && !opts.quick;
    if (!opts.quick) {
      emitProgress(p, { phase: "global", label: "Loading live catalog…", percent: 12 });
    }
    const catalog = await getCatalog(refresh, p);

    const wanted = [];
    if (details.primary_category_slug) {
      wanted.push({
        role: "primary",
        label: details.primary_category,
        slug: details.primary_category_slug,
      });
    }
    if (
      details.secondary_category_slug &&
      details.secondary_category_slug !== details.primary_category_slug
    ) {
      wanted.push({
        role: "secondary",
        label: details.secondary_category,
        slug: details.secondary_category_slug,
      });
    }

    const categoryLists = [];
    if (!opts.quick) {
      for (const cat of wanted) {
        try {
          const cards = await getCategoryCatalog(cat.slug, refresh, cat.label, p);
          if (cards.length) categoryLists.push({ cat, cards });
        } catch {
          /* category page missing or blocked — keep global rank */
        }
      }
    } else {
      for (const cat of wanted) {
        const hit = cacheLookup(`cat:${cat.slug}`, null);
        if (hit && hit.cards.length) categoryLists.push({ cat, cards: hit.cards });
      }
    }

    let picks = [];
    if (!opts.quick) {
      try {
        picks = await getEditorPicks(refresh, p);
      } catch {
        picks = [];
      }
    } else {
      const hit = cacheLookup("picks", null);
      if (hit) picks = hit.cards;
    }

    emitProgress(p, {
      phase: "watching",
      label: opts.quick ? "Refreshing viewers…" : "Watching now…",
      percent: 93,
    });
    let watching = null;
    if (details.video_id) {
      try {
        watching = await watchingNow(details.video_id);
      } catch {
        watching = null;
      }
    }

    emitProgress(p, { phase: "done", label: "Done", percent: 100 });
    const payload = assemblePayload(details, watching, catalog, categoryLists, picks);
    payload.fetched_at = Date.now() / 1000;
    return payload;
  }

  /* Turn raw catalogs into the payload every renderer and the JSON API read.
   * Split out of rankUrl so that a filtered view (see withoutEditorPicks) can
   * rebuild every rank, share and chart from the same code rather than a
   * second, drifting copy of the field list. */
  function assemblePayload(details, watching, catalog, categoryLists, picks) {
    const global = summarizeRank(details, catalog, watching, "browse/live");
    const viewers = watching
      ? watching.num_watching_now
      : global.rank
        ? global.catalog[global.rank - 1].watching_now
        : null;
    const viewerShare = audienceShare(global.catalog, viewers);
    const editor_picks = compareToSet(details, picks, watching);

    const category_ranks = [];
    for (const { cat, cards } of categoryLists) {
      const ranked = summarizeRank(details, cards, watching, "category");
      const likeValue =
        details.likes != null
          ? details.likes
          : (() => {
              const i = matchIndex(details, cards);
              return i >= 0 ? cards[i].likes : null;
            })();
      const liked = summarizeByField(details, ranked.catalog, likeValue, "likes");
      category_ranks.push({
        role: cat.role,
        label: cat.label,
        slug: cat.slug,
        url: `${BASE}/category/${encodeURIComponent(cat.slug)}`,
        rank: ranked.rank,
        catalog_size: ranked.catalog_size,
        found_in_catalog: ranked.found_in_catalog,
        estimated: ranked.estimated,
        rank_source: ranked.rank_source,
        percentile: ranked.percentile,
        top_percent: ranked.top_percent,
        ahead: ranked.ahead,
        behind: ranked.behind,
        neighbors: ranked.neighbors,
        catalog: ranked.catalog,
        likes: likeValue,
        like_rank: liked.rank,
        like_catalog_size: liked.catalog_size,
        like_estimated: liked.estimated,
        like_top_percent: liked.top_percent,
        like_neighbors: liked.neighbors,
        viewer_share: audienceShare(ranked.catalog, viewers),
        like_share: audienceShareField(liked.catalog, likeValue, "likes"),
      });
    }

    return {
      stream: details,
      watching,
      catalog: global.catalog,
      rank: global.rank,
      catalog_size: global.catalog_size,
      found_in_catalog: global.found_in_catalog,
      estimated: global.estimated,
      rank_source: global.rank_source,
      viewers,
      percentile: global.percentile,
      top_percent: global.top_percent,
      ahead: global.ahead,
      behind: global.behind,
      neighbors: global.neighbors,
      category_ranks,
      viewer_share: viewerShare,
      editor_picks,
    };
  }

  function pickKeys(data) {
    const keys = new Set();
    const list = (data.editor_picks && data.editor_picks.catalog) || [];
    for (const card of list) {
      if (card.video_id) keys.add(`v:${card.video_id}`);
      if (card.slug) keys.add(`s:${card.slug}`);
      if (card.channel_url) keys.add(`c:${card.channel_url.toLowerCase()}`);
    }
    return keys;
  }

  function isEditorPick(row, keys) {
    if (!keys || !keys.size) return false;
    if (row.video_id && keys.has(`v:${row.video_id}`)) return true;
    if (row.slug && keys.has(`s:${row.slug}`)) return true;
    if (row.channel_url && keys.has(`c:${row.channel_url.toLowerCase()}`)) return true;
    return false;
  }

  function isSameStream(row, stream) {
    if (!stream) return false;
    if (stream.video_id && row.video_id === stream.video_id) return true;
    if (stream.slug && row.slug === stream.slug) return true;
    return false;
  }

  /* The "ignore Editor Picks" view. Every catalog is refiltered and the whole
   * payload rebuilt through assemblePayload, so ranks, counts, percentiles,
   * shares and charts all answer the same question: where would this stream
   * sit if the promoted streams were not there?
   *
   * The ranked stream itself is never filtered out, even when it is a pick —
   * dropping it would leave nothing to rank. Estimated ranks stay estimated:
   * a stream Rumble has not listed yet was inserted into the catalog by viewer
   * count, and re-summarizing would otherwise present that as a real listing. */
  function withoutEditorPicks(data) {
    const keys = pickKeys(data);
    if (!keys.size) return data;
    const keep = (row) => isSameStream(row, data.stream) || !isEditorPick(row, keys);
    const categoryLists = (data.category_ranks || []).map((c) => ({
      cat: { role: c.role, label: c.label, slug: c.slug },
      cards: (c.catalog || []).filter(keep),
    }));
    const out = assemblePayload(
      data.stream,
      data.watching,
      (data.catalog || []).filter(keep),
      categoryLists,
      []
    );
    out.fetched_at = data.fetched_at;
    out.excludes_editor_picks = true;
    out.editor_picks = null;
    if (data.estimated) {
      out.estimated = true;
      out.rank_source = data.rank_source;
      out.found_in_catalog = data.found_in_catalog;
    }
    for (const cat of out.category_ranks) {
      const was = (data.category_ranks || []).find((c) => c.slug === cat.slug);
      if (!was) continue;
      if (was.estimated) {
        cat.estimated = true;
        cat.rank_source = was.rank_source;
        cat.found_in_catalog = was.found_in_catalog;
      }
      if (was.like_estimated) cat.like_estimated = true;
    }
    return out;
  }

  /* A round-ish step near `target` — 1, 2, 2.5 or 5 times a power of ten — so
   * gridlines land on numbers a person would have chosen. */
  function niceStep(target) {
    if (!(target > 0)) return 1;
    const mag = Math.pow(10, Math.floor(Math.log10(target)));
    const norm = target / mag;
    const step = norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 2.5 ? 2.5 : norm <= 5 ? 5 : 10;
    return step * mag;
  }

  /* Ticks from 0 up to at least `max`, so the top gridline is the ceiling the
   * line is drawn against and nothing touches the edge of the box. */
  function axisTicks(max, count) {
    const step = niceStep(Math.max(max, 1) / Math.max(1, count));
    const ticks = [];
    for (let v = 0; v <= max + step / 2; v += step) ticks.push(Math.round(v * 100) / 100);
    if (ticks[ticks.length - 1] < max) ticks.push(ticks[ticks.length - 1] + step);
    return ticks;
  }

  /* Everything the timeline can draw. `axis` claims one of the two labelled
   * scales; anything else is drawn normalised against its own range, because
   * viewers in the thousands, engagement near 2% and a rank counting down to 1
   * cannot share a ruler. Exact values live in the tooltip and legend. */
  const HISTORY_METRICS = [
    { key: "v", label: "Watching", color: "#c6f04d", axis: "left", fill: true },
    { key: "r", label: "Global rank", color: "#7cc4ff", axis: "right", invert: true },
    { key: "c", label: "Chatters", color: "#f5a97f" },
    { key: "e", label: "Engagement", color: "#c6a0f6", percent: true },
    { key: "m", label: "Messages / min", color: "#8bd5ca" },
    { key: "l", label: "Likes", color: "#eed49f" },
  ];
  /* Deliberately far from the fixed metric colours above: a category rank next
   * to Chatters was two shades of the same salmon. */
  /* What the weather over Rumble is made of. All counts, so they share the left
   * side; the biggest stream and the median differ by three orders of magnitude,
   * which is exactly what the per-metric scaling is for. */
  const CLIMATE_METRICS = [
    { key: "n", label: "Live streams", color: "#c6f04d", axis: "left", fill: true },
    { key: "v", label: "Total viewers", color: "#7cc4ff" },
    { key: "w", label: "With an audience", color: "#a6da95" },
    { key: "mx", label: "Biggest stream", color: "#f5a97f" },
    { key: "p9", label: "90th percentile", color: "#8bd5ca" },
    { key: "md", label: "Median stream", color: "#c6a0f6" },
    { key: "av", label: "Mean stream", color: "#eed49f" },
  ];
  const CLIMATE_DEFAULT = ["n", "v"];

  function climateCaption(series, now) {
    const points = (series && series.points) || [];
    if (!points.length) return "";
    const latest = points[points.length - 1];
    const bits = [
      `${fmt(latest.n)} live right now`,
      `${fmt(latest.v)} watching`,
      `${fmt(latest.w)} with an audience`,
      `median ${fmt(latest.md)} · 90th ${fmt(latest.p9)} · biggest ${fmt(latest.mx)}`,
    ];
    const span = Math.round((latest.t - points[0].t) / 60);
    if (span > 0) {
      bits.push(`${fmt(points.length)} readings over ${span < 60 ? `${span} min` : `${(span / 60).toFixed(1)} h`}`);
    }
    if (series.persisted === false) bits.push("not being saved to disk");
    return bits.join(" · ");
  }

  /* How the field is spread, from the newest reading: most streams have almost
   * nobody watching, and saying so plainly is most of the point. Drawn with the
   * same furniture as the viewer-mix charts so the two read alike. */
  function climateBarsHtml(series) {
    const points = (series && series.points) || [];
    const buckets = (series && series.buckets) || [];
    if (!points.length || !buckets.length) return "";
    const latest = points[points.length - 1];
    const counts = latest.b || [];
    const total = counts.reduce((sum, n) => sum + n, 0) || 1;
    const shares = counts.map((count) => Math.round((1000 * count) / total) / 10);
    const peak = Math.max(1, ...shares);
    const bars = buckets
      .map((bucket, i) => {
        const count = counts[i] || 0;
        const share = shares[i] || 0;
        const label =
          bucket.max == null
            ? `${fmt(bucket.min)}+`
            : bucket.min === bucket.max
              ? fmt(bucket.min)
              : `${fmt(bucket.min)}–${fmt(bucket.max)}`;
        const height = Math.max(share ? 6 : 2, Math.round((share / peak) * 108));
        const tip = `${label} watching: ${fmt(count)} streams (${share}%)`;
        return `<div class="chart-col" title="${escapeHtml(tip)}">
          <span class="chart-pct">${
            count ? `<span class="chart-n">${fmt(count)}</span><span class="chart-p">${share}%</span>` : ""
          }</span>
          <span class="chart-bar-slot"><span class="chart-bar" style="height:${height}px"></span></span>
          <span class="chart-x">${escapeHtml(label)}</span>
        </div>`;
      })
      .join("");
    const quiet = counts[0] || 0;
    return `<div class="chart-grid"><figure class="chart">
      <figcaption>
        <strong>Streams by audience size, now</strong>
        <span>${fmt(latest.n)} live</span>
      </figcaption>
      <div class="chart-plot" aria-label="Live streams by audience size">${bars}</div>
      <p class="chart-stand">${escapeHtml(
        `${fmt(quiet)} of ${fmt(latest.n)} live streams have nobody watching; the biggest has ${fmt(latest.mx)}.`
      )}</p>
    </figure></div>`;
  }

  const CATEGORY_COLORS = ["#ff5d6e", "#a6da95", "#91d7e3", "#f5bde6"];
  const HISTORY_DEFAULT = ["v", "r"];

  /* A stream carries a broad category (Gaming) and one subcategory. Rumble files
   * both a genre — Role Playing Games — and an individual game — Sea of Stars —
   * at that same level, and swaps between them mid-stream, so the subcategory is
   * one line: the rank in whatever it is filed under at that moment. The switch
   * markers say when it changed and the tooltip names it.
   *
   * Which slug is which comes from the snapshot (`cp`); histories recorded
   * before that fall back to the stream's current primary, then to whichever
   * slug turns up in the most points, since a game comes and goes while the
   * category stays. */
  function categoryContext(points, categoryLabels, currentPrimary) {
    const counts = Object.create(null);
    for (const point of points || []) {
      for (const slug of Object.keys(point.cr || {})) {
        counts[slug] = (counts[slug] || 0) + 1;
      }
    }
    const byFrequency = Object.keys(counts).sort((a, b) => counts[b] - counts[a]);

    function primaryOf(point) {
      const cats = point.cr;
      if (!cats) return null;
      if (point.cp && cats[point.cp] != null) return point.cp;
      if (currentPrimary && cats[currentPrimary] != null) return currentPrimary;
      for (const slug of byFrequency) if (cats[slug] != null) return slug;
      return null;
    }

    function subOf(point) {
      const cats = point.cr;
      if (!cats) return null;
      const primary = primaryOf(point);
      const rest = Object.keys(cats).filter((slug) => slug !== primary);
      return rest.length ? rest[0] : null;
    }

    /* Every subcategory the stream passed through, oldest first. */
    function subSlugs() {
      const out = [];
      for (const point of points || []) {
        const slug = subOf(point);
        if (slug && out.indexOf(slug) < 0) out.push(slug);
      }
      return out;
    }

    return {
      primaryOf,
      subOf,
      subSlugs,
      /* The broad category's own name, for labelling its line. */
      primaryLabel() {
        for (const point of points || []) {
          const slug = primaryOf(point);
          if (slug) return prettyCategory(slug, categoryLabels);
        }
        return "Category";
      },
      subLabel(point) {
        const slug = subOf(point);
        return slug ? prettyCategory(slug, categoryLabels) : null;
      },
      name: (slug) => prettyCategory(slug, categoryLabels),
      hasPrimary: (points || []).some((p) => primaryOf(p)),
      hasSub: (points || []).some((p) => subOf(p)),
    };
  }

  // Words a title leaves in lower case — "Sea of Stars", not "Sea Of Stars".
  const SMALL_WORDS = ["of", "the", "a", "an", "and", "or", "in", "on", "at", "to", "vs"];

  function prettyCategory(slug, categoryLabels) {
    const known = categoryLabels && categoryLabels[slug];
    if (known) return known;
    return String(slug)
      .split("-")
      .map((word, i) => {
        if (!word) return word;
        if (i && SMALL_WORDS.indexOf(word) >= 0) return word;
        return word[0].toUpperCase() + word.slice(1);
      })
      .join(" ");
  }

  function metricValue(point, key, context) {
    if (key === "cr:primary" || key === "cr:sub") {
      if (!point.cr || !context) return undefined;
      const slug = key === "cr:primary" ? context.primaryOf(point) : context.subOf(point);
      return slug ? point.cr[slug] : undefined;
    }
    if (key.indexOf("cr:") === 0) {
      const slug = key.slice(3);
      return point.cr ? point.cr[slug] : undefined;
    }
    return point[key];
  }

  function formatMetric(meta, value) {
    if (value == null) return "—";
    if (meta.invert) return `#${fmt(value)}`;
    if (meta.percent) return fmtShare(value);
    return fmt(value);
  }

  /** Every metric the series actually carries, category ranks included. */
  function availableMetrics(points, categoryLabels, context, registry) {
    const out = [];
    /* A different kind of series brings its own metrics — the climate is not
     * made of viewers and ranks — but everything below this line is the same. */
    if (registry) {
      return registry.filter((meta) => points.some((p) => p[meta.key] != null));
    }
    for (const meta of HISTORY_METRICS) {
      if (points.some((p) => p[meta.key] != null)) out.push(meta);
    }
    const ctx = context || categoryContext(points, categoryLabels);
    if (ctx.hasPrimary) {
      out.push({
        key: "cr:primary",
        label: `${ctx.primaryLabel()} rank`,
        color: CATEGORY_COLORS[0],
        invert: true,
      });
    }
    if (ctx.hasSub) {
      out.push({
        key: "cr:sub",
        label: "Subcategory rank",
        color: CATEGORY_COLORS[1],
        invert: true,
      });
      /* The individual genres and games are still offered underneath, for
       * anyone who wants one of them on its own. */
      ctx.subSlugs().forEach((slug, i) => {
        out.push({
          key: `cr:${slug}`,
          label: `${ctx.name(slug)} rank`,
          color: CATEGORY_COLORS[(i + 2) % CATEGORY_COLORS.length],
          invert: true,
          detail: true,
        });
      });
    }
    return out;
  }

  /* When the stream changed what it was filed under — swapping games, usually.
   * Derived from the ranked points rather than recorded separately: each one
   * carries the categories it was ranked in, so a change between two of them is
   * the switch. Only ranked points carry categories, so the moment is known no
   * more precisely than the ranks either side of it. */
  /* Where a stream stopped waiting and began. Points recorded before the start
   * carry st=1; the first one without it is the moment it went live, which is
   * worth marking because everything after it means something different. */
  function wentLiveAt(points) {
    let waited = false;
    for (const point of points || []) {
      if (point.st === 1) {
        waited = true;
        continue;
      }
      if (waited) return point.t;
    }
    return null;
  }

  function categorySwitches(points, categoryLabels) {
    /* The payload only knows the categories the stream is in now, so a game it
     * has since left has no label to look up — prettyCategory tidies the slug
     * instead of printing "atelier-ryza" at someone. */
    const name = (slug) => prettyCategory(slug, categoryLabels);
    const out = [];
    let previous = null;
    for (const point of points || []) {
      if (!point.cr) continue;
      const slugs = Object.keys(point.cr).sort();
      if (previous) {
        const added = slugs.filter((slug) => previous.indexOf(slug) < 0);
        const removed = previous.filter((slug) => slugs.indexOf(slug) < 0);
        if (added.length || removed.length) {
          out.push({
            t: point.t,
            added: added.map(name),
            removed: removed.map(name),
            added_slugs: added,
            removed_slugs: removed,
          });
        }
      }
      previous = slugs;
    }
    return out;
  }

  /* Smallest 1/2/5 x 10^k at or above a value — a floor for a log axis that is
   * a number a person would have picked. */
  function logBound(value) {
    if (!(value > 1)) return 1;
    const mag = Math.pow(10, Math.floor(Math.log10(value)));
    for (const step of [1, 2, 5, 10]) {
      if (mag * step >= value) return mag * step;
    }
    return mag * 10;
  }

  /** 1, 2, 5, 10, 20, 50 … inside a log range, thinned to about five labels. */
  function logTicks(top, bottom) {
    const out = [];
    for (let mag = 1; mag <= bottom; mag *= 10) {
      for (const step of [1, 2, 5]) {
        const value = mag * step;
        if (value >= top && value <= bottom && out.indexOf(value) < 0) out.push(value);
      }
    }
    if (out.indexOf(top) < 0) out.unshift(top);
    if (out.indexOf(bottom) < 0) out.push(bottom);
    if (out.length <= 5) return out;
    /* Keep the ends and spread the rest evenly, rather than repeatedly cutting
     * the middle out — that leaves #1 #2 #5 #200 #500 and a hole where most of
     * the scale is. */
    const keep = [];
    for (let i = 0; i < 5; i++) {
      keep.push(out[Math.round((i * (out.length - 1)) / 4)]);
    }
    return keep.filter((v, i) => keep.indexOf(v) === i);
  }

  /* How the two scales behave. Rank is logarithmic by default: the climb from
   * #3 to #2 is a real change and the drift from #310 to #300 is not, and a
   * linear axis says the opposite. */
  const HISTORY_SCALE_DEFAULT = {
    logRank: true,
    anchorTop: true,
    zeroBase: true,
    /* Off by default: a chat line squashed against the floor is the honest
     * picture but not always the one you want, so it is asked for. */
    sharedCounts: false,
  };
  // Closest two axis numbers may sit before one gets moved and tethered.
  const LABEL_MIN_GAP = 12;
  // Room above the plot for the event rail, when there is anything to put in it.
  const EVENT_RAIL_HEIGHT = 18;
  const HISTORY_SCALE_TOGGLES = [
    { key: "logRank", label: "Log rank scale" },
    { key: "anchorTop", label: "Anchor #1 at top" },
    { key: "zeroBase", label: "Counts from zero" },
    { key: "sharedCounts", label: "Counts on one scale" },
  ];

  /* Geometry for the timeline: the scales, the ticks, and the plot box. Shared
   * by the renderer and by the hover handler, which has to turn a cursor
   * position back into a sample — two copies of this arithmetic would drift.
   *
   * Metrics of a kind share a side: ranks read down the right, counts and rates
   * down the left. A metric alone on its side gets a full labelled axis; when
   * several share one, each prints its own range in its own colour, because
   * viewers in the thousands and engagement near 2% have no common ruler. */
  function historyModel(points, enabled, categoryLabels, scales, currentPrimary, registry) {
    const scale = Object.assign({}, HISTORY_SCALE_DEFAULT, scales || {});
    const context = categoryContext(points, categoryLabels, currentPrimary);
    const W = 720;
    const H = 240;
    /* Events get a rail of their own above the plot. Inside it, their labels
     * competed with the lines for the same pixels. */
    const events = categorySwitches(points, categoryLabels);
    const started = wentLiveAt(points);
    if (started) {
      events.push({ t: started, added: [], removed: [], went_live: true });
      events.sort((a, b) => a.t - b.t);
    }
    const headH = events.length ? EVENT_RAIL_HEIGHT : 0;
    const pad = { t: 14 + headH, r: 62, b: 42, l: 62 };
    const plotW = W - pad.l - pad.r;
    const plotH = H - pad.t - pad.b;
    const t0 = points.length ? points[0].t : 0;
    const t1 = points.length ? points[points.length - 1].t : 1;
    const span = Math.max(1, t1 - t0);
    const wanted = enabled && enabled.length ? enabled : HISTORY_DEFAULT;
    const offered = availableMetrics(points, categoryLabels, context, registry);
    let metrics = offered.filter((m) => wanted.indexOf(m.key) >= 0);
    /* A choice saved before the category metrics were merged names lines that
     * no longer exist; fall back rather than draw an empty box — to the usual
     * pair, or to whatever this series does carry. */
    if (!metrics.length) {
      metrics = offered.filter((m) => HISTORY_DEFAULT.indexOf(m.key) >= 0);
      if (!metrics.length && offered.length) metrics = offered.slice(0, 2);
    }

    const lines = metrics.map((meta) => {
      const pts = [];
      for (const point of points) {
        const value = metricValue(point, meta.key, context);
        if (value == null) continue;
        /* The game line spans many games, so each reading remembers which one —
         * the tooltip needs it even when the cursor lands between ranks. */
        const note = meta.key === "cr:sub" ? context.subLabel(point) : null;
        pts.push(note ? { t: point.t, value, note } : { t: point.t, value });
      }
      const values = pts.map((p) => p.value);
      return {
        meta,
        pts,
        low: values.length ? Math.min(...values) : 0,
        high: values.length ? Math.max(...values) : 1,
        side: meta.invert ? "right" : "left",
      };
    });

    const axisLabels = [];
    let gridTicks = null;

    /* A count sharing the left side: its own range across the middle of the
     * box. A series that never moved is centred rather than pinned to an edge,
     * where it would read as the most or least it could possibly be — except
     * at zero, which is not an unknown position but the floor. Nobody chatting
     * is a fact, and a flat line across the middle says the opposite of it. */
    function banded(line) {
      const range = line.high - line.low;
      const flatAtZero = range <= 1e-9 && line.high <= 1e-9;
      return (value) => {
        const share = flatAtZero ? 0 : range > 1e-9 ? (value - line.low) / range : 0.5;
        return pad.t + plotH * 0.08 + (1 - share) * plotH * 0.84;
      };
    }

    /* Ranks are all the same kind of number, so they share one scale and can be
     * read against each other — #2 in a category really is above #41 globally.
     * Counts are not: viewers and chatters on one ruler would flatten one of
     * them, so they keep their own bands and their own coloured numbers. */
    function rankScale(low, high) {
      const top = scale.anchorTop ? 1 : Math.max(1, low);
      const bottom = scale.logRank
        ? Math.max(logBound(high), top * 2)
        : Math.max(high, top + 1);
      if (high === low && !scale.anchorTop) {
        return { y: () => pad.t + plotH / 2, ticks: [low] };
      }
      const y = scale.logRank
        ? (r) =>
            pad.t +
            (Math.log(Math.max(top, Math.max(1, r)) / top) / Math.log(bottom / top)) * plotH
        : (r) => pad.t + ((Math.max(1, r) - top) / Math.max(1, bottom - top)) * plotH;
      const ticks = scale.logRank
        ? logTicks(top, bottom)
        : Array.from(new Set([top, Math.round((top + bottom) / 2), bottom]));
      return { y, ticks };
    }

    for (const side of ["left", "right"]) {
      const group = lines.filter((l) => l.side === side);
      if (!group.length) continue;

      if (side === "right") {
        const low = Math.min(...group.map((l) => l.low));
        const high = Math.max(...group.map((l) => l.high));
        const built = rankScale(low, high);
        for (const line of group) {
          line.y = built.y;
          line.solo = group.length === 1;
          line.shared = true;
        }
        for (const tick of built.ticks) {
          /* One axis serving every rank line, so it belongs to none of them —
           * left uncoloured on purpose. */
          axisLabels.push({ side, y: built.y(tick), text: `#${fmt(tick)}`, color: null });
        }
        continue;
      }

      if (group.length === 1) {
        const line = group[0];
        line.solo = true;
        if (scale.zeroBase || line.high === line.low) {
          const ticks = axisTicks(line.high, 4);
          const top = ticks[ticks.length - 1] || 1;
          line.y = (v) => pad.t + plotH - (v / top) * plotH;
          gridTicks = ticks.map((v) => ({ y: line.y(v), zero: v === 0 }));
          for (const tick of ticks) {
            axisLabels.push({
              side,
              y: line.y(tick),
              text: line.meta.percent ? fmtShare(tick) : fmt(tick),
              color: line.meta.color,
            });
          }
        } else {
          /* Fitted to what actually happened: a stream sitting between 1,400
           * and 1,800 viewers has no shape at all when the axis starts at 0. */
          const step = niceStep((line.high - line.low) / 3);
          const floorValue = Math.max(0, Math.floor(line.low / step) * step);
          const ceilValue = Math.ceil(line.high / step) * step;
          const range = Math.max(step, ceilValue - floorValue);
          line.y = (v) => pad.t + plotH - ((v - floorValue) / range) * plotH;
          const ticks = [];
          for (let v = floorValue; v <= ceilValue + step / 2; v += step) ticks.push(v);
          gridTicks = ticks.map((v) => ({ y: line.y(v), zero: v === 0 }));
          for (const tick of ticks) {
            axisLabels.push({
              side,
              y: line.y(tick),
              text: line.meta.percent ? fmtShare(tick) : fmt(tick),
              color: line.meta.color,
            });
          }
        }
      } else if (scale.sharedCounts && group.filter((l) => !l.meta.percent).length > 1) {
        /* One ruler for the counts, so chatters can be read against viewers
         * rather than against themselves. It makes a chat line sit near the
         * floor, which is the truth: a few dozen people talking out of
         * thousands watching. A percentage cannot join them — 2% against 1,800
         * would be a flat line on the axis — so it keeps its own band. */
        const sharing = group.filter((l) => !l.meta.percent);
        const apart = group.filter((l) => l.meta.percent);
        const high = Math.max(...sharing.map((l) => l.high), 1);
        /* The real floor across the sharing lines — forcing it to zero here
         * would make "counts from zero" the only behaviour available. */
        const low = Math.min(...sharing.map((l) => l.low));
        let scaleFor;
        let ticks;
        if (scale.zeroBase) {
          ticks = axisTicks(high, 4);
          const top = ticks[ticks.length - 1] || 1;
          scaleFor = (v) => pad.t + plotH - (v / top) * plotH;
        } else {
          const step = niceStep(Math.max(1, high - low) / 3);
          const floorValue = Math.max(0, Math.floor(low / step) * step);
          const ceilValue = Math.ceil(high / step) * step;
          const range = Math.max(step, ceilValue - floorValue);
          scaleFor = (v) => pad.t + plotH - ((v - floorValue) / range) * plotH;
          ticks = [];
          for (let v = floorValue; v <= ceilValue + step / 2; v += step) ticks.push(v);
        }
        for (const line of sharing) {
          line.y = scaleFor;
          line.solo = false;
          line.shared = true;
        }
        gridTicks = ticks.map((v) => ({ y: scaleFor(v), zero: v === 0 }));
        for (const tick of ticks) {
          /* One axis for several series belongs to none of them. */
          axisLabels.push({ side, y: scaleFor(tick), text: fmt(tick), color: null });
        }
        apart.forEach((line) => {
          line.solo = false;
          line.y = banded(line);
          axisLabels.push({
            side,
            y: line.y(line.high),
            text: formatMetric(line.meta, line.high),
            color: line.meta.color,
          });
          if (line.high !== line.low) {
            axisLabels.push({
              side,
              y: line.y(line.low),
              text: formatMetric(line.meta, line.low),
              color: line.meta.color,
            });
          }
        });
      } else {
        /* Each label starts at the height it describes; the declutter pass
         * below moves the ones that would overlap and tethers them back. */
        group.forEach((line) => {
          line.solo = false;
          line.y = banded(line);
          axisLabels.push({
            side,
            y: line.y(line.high),
            text: formatMetric(line.meta, line.high),
            color: line.meta.color,
          });
          if (line.high !== line.low) {
            axisLabels.push({
              side,
              y: line.y(line.low),
              text: formatMetric(line.meta, line.low),
              color: line.meta.color,
            });
          }
        });
      }
    }

    /* Along the rail, left to right, nudged apart when two switches land close
     * together and tethered back to the moment they happened. */
    const railEvents = [];
    for (const event of events) {
      if (event.t < t0 || event.t > t1) continue;
      const text = event.went_live
        ? "went live"
        : event.added.length
          ? `→ ${event.added.join(", ")}`
          : `left ${event.removed.join(", ")}`;
      railEvents.push({
        t: event.t,
        text,
        at: pad.l + ((event.t - t0) / Math.max(1, t1 - t0)) * plotW,
      });
    }
    railEvents.sort((a, b) => a.at - b.at);
    let cursor = -Infinity;
    for (const event of railEvents) {
      /* No text metrics in here, so estimate: the rail font is 10px. */
      const width = event.text.length * 5.1 + 10;
      event.x = Math.max(event.at, cursor);
      cursor = event.x + width;
    }
    const overshoot = railEvents.length
      ? railEvents[railEvents.length - 1].x +
        railEvents[railEvents.length - 1].text.length * 5.1 -
        (W - pad.r)
      : 0;
    if (overshoot > 0) {
      for (const event of railEvents) event.x = Math.max(pad.l, event.x - overshoot);
    }
    for (const event of railEvents) event.moved = Math.abs(event.x - event.at) > 1.5;

    /* Two numbers a few pixels apart are two numbers nobody can read. Push the
     * crowded ones apart and remember where each one belongs, so the renderer
     * can tether it back to its real height with a leader line. */
    for (const side of ["left", "right"]) {
      const group = axisLabels.filter((l) => l.side === side).sort((a, b) => a.y - b.y);
      for (const label of group) label.at = label.y;
      for (let i = 1; i < group.length; i++) {
        const gap = group[i].y - group[i - 1].y;
        if (gap < LABEL_MIN_GAP) group[i].y = group[i - 1].y + LABEL_MIN_GAP;
      }
      /* Pushing down can walk the last one off the bottom; walk them back up. */
      const overflow = group.length
        ? group[group.length - 1].y - (pad.t + plotH + 6)
        : 0;
      if (overflow > 0) {
        for (const label of group) label.y = Math.max(pad.t - 2, label.y - overflow);
      }
      for (const label of group) label.moved = Math.abs(label.y - label.at) > 1.5;
    }

    return {
      W,
      H,
      pad,
      plotW,
      plotH,
      t0,
      t1,
      span,
      lines,
      context,
      switches: events,
      events: railEvents,
      headH,
      axisLabels,
      gridTicks,
      leftMeta: (lines.find((l) => l.side === "left" && l.solo) || {}).meta || null,
      rightMeta: (lines.find((l) => l.side === "right" && l.solo) || {}).meta || null,
      x: (t) => pad.l + ((t - t0) / span) * plotW,
      timeAt: (px) => t0 + ((px - pad.l) / plotW) * span,
    };
  }

  /** Index of the sample nearest `t`, for turning a cursor into a reading. */
  function nearestIndex(points, t) {
    if (!points || !points.length) return -1;
    let lo = 0;
    let hi = points.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (points[mid].t < t) lo = mid + 1;
      else hi = mid;
    }
    const before = points[lo - 1];
    if (before && Math.abs(before.t - t) <= Math.abs(points[lo].t - t)) return lo - 1;
    return lo;
  }

  /* Hand-rolled SVG. The chosen metrics share one time axis; each side of the
   * chart carries the numbers for the metrics drawn against it, in their own
   * colours. The guide and markers are drawn hidden — the hover handler moves
   * them. */
  function historySvg(points, startedAt, enabled, categoryLabels, scales, currentPrimary, registry) {
    const m = historyModel(points, enabled, categoryLabels, scales, currentPrimary, registry);
    const { pad, plotH, plotW, W, H } = m;
    const right = W - pad.r;
    const floor = pad.t + plotH;

    const grid = (m.gridTicks || [0, 0.5, 1].map((f) => ({ y: pad.t + f * plotH })))
      .map(
        (tick) =>
          `<line class="hg${tick.zero ? " hg-base" : ""}" x1="${pad.l}" y1="${tick.y.toFixed(1)}" x2="${right}" y2="${tick.y.toFixed(1)}"></line>`
      )
      .join("");

    const axis = m.axisLabels
      .map((label) => {
        const isLeft = label.side === "left";
        const textX = isLeft ? pad.l - 10 : right + 10;
        /* An elbow from the moved number back to the height it describes. */
        const leader = label.moved
          ? `<polyline class="ha-leader" ${label.color ? `style="stroke:${label.color}"` : ""} points="${
              isLeft ? pad.l - 8 : right + 8
            },${label.y.toFixed(1)} ${isLeft ? pad.l - 4 : right + 4},${label.y.toFixed(1)} ${
              isLeft ? pad.l : right
            },${label.at.toFixed(1)}"></polyline>`
          : "";
        return `${leader}<text class="ha ha-metric${isLeft ? " ha-l" : ""}" ${
          label.color ? `style="fill:${label.color}"` : ""
        } x="${textX}" y="${(label.y + 3.5).toFixed(1)}">${escapeHtml(label.text)}</text>`;
      })
      .join("");

    /* Four time labels across the axis, on real sample times. Wall clock on
     * top; how far into the stream underneath, when we know when it started —
     * "half an hour in" and "6:22 PM" answer different questions. */
    const steps = 4;
    const timeAxis = Array.from({ length: steps + 1 }, (_, i) => {
      const t = m.t0 + (m.span * i) / steps;
      const px = m.x(t);
      const anchor = i === 0 ? "start" : i === steps ? "end" : "middle";
      const into = startedAt ? elapsedLabel(t - startedAt) : "";
      return `<line class="hg hg-t" x1="${px.toFixed(1)}" y1="${floor}" x2="${px.toFixed(1)}" y2="${floor + 4}"></line>
        <text class="ha" style="text-anchor:${anchor}" x="${px.toFixed(1)}" y="${H - 16}">${clockAt(t)}</text>
        ${into ? `<text class="ha ha-into" style="text-anchor:${anchor}" x="${px.toFixed(1)}" y="${H - 4}">${into} in</text>` : ""}`;
    }).join("");

    const series = m.lines
      .map((line) => {
        if (!line.pts.length) return "";
        const path = line.pts
          .map((p) => `${m.x(p.t).toFixed(1)},${line.y(p.value).toFixed(1)}`)
          .join(" ");
        const area =
          line.meta.fill && line.solo && line.side === "left"
            ? `<polygon class="hv-fill" style="fill:${line.meta.color}" points="${m.x(line.pts[0].t).toFixed(1)},${floor} ${path} ${m.x(line.pts[line.pts.length - 1].t).toFixed(1)},${floor}"></polygon>`
            : "";
        /* A metric measured only now and then — rank, and the category ranks —
         * is dashed, so nobody reads a straight run between two of them as a
         * measurement that was never taken. Dots go on top only while they are
         * still countable; past that they merge into a caterpillar. */
        const sparse = line.pts.length <= points.length * 0.6;
        const dots =
          sparse && line.pts.length <= 20
            ? line.pts
                .map(
                  (p) =>
                    `<circle class="hs-dot" style="fill:${line.meta.color}" cx="${m.x(p.t).toFixed(1)}" cy="${line.y(p.value).toFixed(1)}" r="3"></circle>`
                )
                .join("")
            : "";
        const overlay = line.solo ? "" : " hs-overlay";
        const stroke =
          line.pts.length > 1
            ? `<polyline class="hs-line${sparse ? " hs-sparse" : ""}${overlay}" style="stroke:${line.meta.color}" points="${path}"></polyline>`
            : "";
        return area + stroke + dots;
      })
      .join("");

    /* One marker per drawn series: they are sampled at different rates, so the
     * cursor lands on a different reading of each. */
    const marks = m.lines
      .map(
        (line, i) =>
          `<circle class="hmark" data-line="${i}" style="fill:${line.meta.color}" cx="0" cy="0" r="4" hidden></circle>`
      )
      .join("");

    /* Events live on their own rail above the plot: the marker still runs the
     * full height, so you can see when it happened against every line, but the
     * words sit where nothing else is drawn. */
    const switches = m.events
      .map((event) => {
        const px = m.x(event.t);
        const railY = pad.t - 6;
        const tether = event.moved
          ? `<polyline class="ha-leader hswitch-leader" points="${event.x.toFixed(1)},${railY + 2} ${event.x.toFixed(1)},${(pad.t - 3).toFixed(1)} ${px.toFixed(1)},${pad.t}"></polyline>`
          : "";
        return `<line class="hswitch" x1="${px.toFixed(1)}" y1="${pad.t}" x2="${px.toFixed(1)}" y2="${floor}"></line>
          ${tether}<text class="ha hswitch-label" x="${event.x.toFixed(1)}" y="${railY}">${escapeHtml(event.text)}</text>`;
      })
      .join("");

    const hover = `<line class="hguide" x1="0" y1="${pad.t}" x2="0" y2="${floor}" hidden></line>
      ${marks}
      <rect class="hcatch" x="${pad.l}" y="${pad.t}" width="${plotW}" height="${plotH}"></rect>`;

    const legend = m.lines
      .map(
        (line) =>
          `<span class="hkey"><span class="key" style="background:${line.meta.color}"></span>${escapeHtml(
            line.meta.key === "cr:sub" && line.pts.length && line.pts[line.pts.length - 1].note
              ? `${line.meta.label} · ${line.pts[line.pts.length - 1].note}`
              : line.meta.label
          )}${
            /* Which axis to read it against — whichever side it is actually on,
             * now that counts can share one too. */
            line.shared || line.solo
              ? ` (${line.side}${line.meta.invert ? ", #1 at top" : ""})`
              : ""
          }</span>`
      )
      .join("");

    return `<svg viewBox="0 0 ${W} ${H}" class="hchart" role="img" aria-label="Stream metrics over time">
      ${grid}${timeAxis}${switches}${series}${axis}${hover}
    </svg>
    <div class="htip" hidden></div>
    <p class="hlegend">${legend}${
      m.lines.some((l) => !l.solo && !l.shared)
        ? '<span class="hkey hnote">sharing the left — each line keeps its own scale</span>'
        : m.lines.filter((l) => l.side === "left" && l.shared).length > 1
          ? '<span class="hkey hnote">counts share one scale</span>'
          : ""
    }</p>`;
  }

  /** The primary category slug a series last recorded, for old histories. */
  function primarySlugFromPoints(points) {
    for (let i = (points || []).length - 1; i >= 0; i--) {
      if (points[i].cp) return points[i].cp;
    }
    return null;
  }

  /* Probing costs a request per stream, so only ask about the ones that could
   * plausibly still be running: sampling stopped recently, and there is a link
   * to rank. A stream recorded days ago is not coming back. */
  function maybeStillLive(entry, now) {
    if (!entry || entry.tracked) return false;
    if (!entry.url && !entry.slug) return false;
    if (!entry.last_at) return false;
    return (now || Date.now() / 1000) - entry.last_at < 3600;
  }

  function recordingUrl(entry) {
    if (!entry) return null;
    if (entry.url) return entry.url;
    return entry.slug ? `${BASE}/${entry.slug}.html` : null;
  }

  /** A recording's name for a list row: what it was called, else its id. */
  function recordingLabel(entry) {
    if (!entry) return "";
    return entry.title || `Video ${entry.video_id}`;
  }

  /** Everything about a recording worth matching a typed word against. */
  function recordingHaystack(entry) {
    if (!entry) return "";
    return [
      entry.title,
      entry.channel,
      entry.video_id,
      entry.slug,
      ...Object.values(entry.categories || {}),
    ]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
  }

  const RECORDING_FILTERS = [
    { key: "all", label: "All" },
    { key: "live", label: "Recording" },
    { key: "past", label: "Ended" },
  ];

  /** The rows to show, given what has been typed and which filter is on.
   *
   * Every word has to match, not any of them: typing more narrows the list,
   * which is what a search box is for. Order is left as it came — newest
   * first, from the store.
   */
  function filterRecordings(streams, opts) {
    const { query = "", filter = "all", channel = "" } = opts || {};
    const terms = String(query || "")
      .toLowerCase()
      .split(/\s+/)
      .filter(Boolean);
    return (streams || []).filter((entry) => {
      const live = Boolean(entry.recording || entry.tracked);
      if (filter === "live" && !live) return false;
      if (filter === "past" && live) return false;
      if (channel && recordingChannelKey(entry) !== channel) return false;
      if (!terms.length) return true;
      const hay = recordingHaystack(entry);
      return terms.every((term) => hay.includes(term));
    });
  }

  /** Who a recording belongs to, as something two spellings agree on. */
  function recordingChannelKey(entry) {
    if (!entry) return "";
    const url = String(entry.channel_url || "").split("?")[0].replace(/\/+$/, "");
    return (url || String(entry.channel || "")).toLowerCase();
  }

  /** The accounts present in a list, for the dropdown, with how many each has. */
  function recordingChannels(streams) {
    const found = new Map();
    for (const entry of streams || []) {
      const key = recordingChannelKey(entry);
      if (!key) continue;
      const existing = found.get(key);
      if (existing) existing.count += 1;
      else found.set(key, { key, label: entry.channel || entry.channel_url, count: 1 });
    }
    return [...found.values()].sort((a, b) =>
      String(a.label).localeCompare(String(b.label), undefined, { sensitivity: "base" })
    );
  }

  const RECORDING_SORTS = [
    { key: "recent", label: "Newest" },
    { key: "audience", label: "Audience" },
    { key: "runtime", label: "Runtime" },
    { key: "rank", label: "Best rank" },
  ];

  /** What each sort reads, and which way is "better". */
  const SORT_KEYS = {
    recent: (entry) => entry.first_at || entry.last_at || entry.updated_at,
    audience: (entry) => entry.peak_viewers,
    runtime: (entry) => entry.duration_seconds,
    /* #1 is the best rank, so this one is the only ascending sort. */
    rank: (entry) => entry.best_rank,
  };

  /** Order a list, leaving what it cannot measure at the bottom.
   *
   * A recording with no rank is not rank zero and not the worst rank either;
   * it has no rank. Sorting it as a number would either crown it or bury it,
   * so it goes after everything that can be compared, in the order it came.
   */
  function sortRecordings(streams, key) {
    const read = SORT_KEYS[key];
    const all = [...(streams || [])];
    if (!read) return all;
    const ascending = key === "rank";
    return all
      .map((entry, index) => ({ entry, index, value: read(entry) }))
      .sort((a, b) => {
        const aMissing = a.value == null;
        const bMissing = b.value == null;
        if (aMissing || bMissing) {
          if (aMissing && bMissing) return a.index - b.index;
          return aMissing ? 1 : -1;
        }
        if (a.value === b.value) return a.index - b.index;
        return ascending ? a.value - b.value : b.value - a.value;
      })
      .map((row) => row.entry);
  }

  const RECORDINGS_PER_PAGE = 12;

  /** One page of a list, and enough about the rest to describe it.
   *
   * The page number is clamped rather than trusted: filtering a list while
   * standing on page four has to land somewhere, and the last page is a better
   * answer than an empty one.
   */
  function pageOf(items, page, perPage) {
    const all = items || [];
    const size = Math.max(1, perPage || RECORDINGS_PER_PAGE);
    const pages = Math.max(1, Math.ceil(all.length / size));
    const current = Math.min(Math.max(1, Math.floor(page) || 1), pages);
    const from = (current - 1) * size;
    return {
      items: all.slice(from, from + size),
      page: current,
      pages,
      total: all.length,
      first: all.length ? from + 1 : 0,
      last: Math.min(all.length, from + size),
    };
  }

  /* Sampling stopping is all we know; nothing on disk says a stream ended. A
   * series nobody has added to in a few sample intervals is treated as over,
   * which is wrong for a few minutes after a server restart and right for
   * everything that actually finished. */
  /** Has anything been written to this series lately? */
  function seriesIsFresh(series, now) {
    if (!series || !series.last_at) return false;
    const gap = Math.max(5 * (series.sample_seconds || 30), 300);
    return (now || Date.now() / 1000) - series.last_at <= gap;
  }

  function seriesIsLive(series, now) {
    if (!series || series.tracked === false) return false;
    return seriesIsFresh(series, now);
  }

  /* The line under the chart heading. Pure so it can be tested without a DOM,
   * and so an ended run never has its length measured against the clock. */
  function historyCaption(series, opts) {
    const options = opts || {};
    const points = (series && series.points) || [];
    if (!points.length) return "";
    const now = options.now || Date.now() / 1000;
    const live = options.live != null ? options.live : seriesIsLive(series, now);
    const startedAt = series.started_at || null;
    const first = points[0].t;
    const last = points[points.length - 1].t;
    const bits = [];
    const spanLabel = (seconds) => {
      const mins = Math.round(seconds / 60);
      return mins < 60 ? `${mins} min` : `${(mins / 60).toFixed(1)} h`;
    };
    /* Recording usually starts after the stream did — the app has to be told
     * about it first — so the run and what we have of it are different lengths
     * and saying only one of them is misleading. */
    const partial = startedAt && first - startedAt > 120;
    if (startedAt) {
      if (live) {
        bits.push(`live since ${clockAt(startedAt)} · running ${elapsedLabel(now - startedAt)}`);
      } else if (partial) {
        bits.push(
          `${spanLabel(last - first)} of a ${elapsedLabel(last - startedAt)} run · ${clockAt(first)} → ${clockAt(last)}`
        );
      } else {
        bits.push(`ran ${elapsedLabel(last - startedAt)} · ${clockAt(startedAt)} → ${clockAt(last)}`);
      }
    } else if (!live) {
      bits.push(`${clockAt(first)} → ${clockAt(last)}`);
    }
    bits.push(
      partial && !live
        ? `${fmt(points.length)} samples`
        : `${fmt(points.length)} samples over ${spanLabel(last - first)}`
    );
    const viewers = points.filter((p) => p.v != null).map((p) => p.v);
    if (viewers.length) bits.push(`peak ${fmt(Math.max(...viewers))} watching`);
    const ranks = points.filter((p) => p.r != null).map((p) => p.r);
    if (ranks.length) bits.push(`best #${fmt(Math.min(...ranks))} global`);
    const waited = points.filter((p) => p.st === 1);
    if (waited.length) {
      const start = wentLiveAt(points);
      bits.push(
        start
          ? `${spanLabel(start - waited[0].t)} of pre-stream, ${fmt(Math.max(...waited.map((p) => p.v || 0)))} waiting at most`
          : `waiting to start · ${fmt(waited[waited.length - 1].v || 0)} here already`
      );
    }
    const switched = categorySwitches(points, options.categoryLabels);
    if (switched.length) {
      const lastSwitch = switched[switched.length - 1];
      bits.push(
        switched.length === 1
          ? `switched to ${lastSwitch.added.join(", ") || "another category"} at ${clockAt(lastSwitch.t)}`
          : `${switched.length} category switches, last at ${clockAt(lastSwitch.t)}`
      );
    }
    if (series.persisted === false) bits.push("not being saved to disk");
    return bits.join(" · ");
  }

  /** Where to download a recording from. `window` limits it to what is on screen. */
  function historyExportUrl(base, videoId, format, window) {
    const query = [`video_id=${encodeURIComponent(videoId || "")}`, `format=${format || "csv"}`];
    const limits = window || {};
    if (limits.minutes) query.push(`minutes=${limits.minutes}`);
    if (limits.since) query.push(`since=${limits.since}`);
    if (limits.until) query.push(`until=${limits.until}`);
    return `${base || ""}/api/history/export?${query.join("&")}`;
  }

  function clockAt(epoch, withSeconds) {
    return new Date(epoch * 1000).toLocaleTimeString(
      [],
      withSeconds
        ? { hour: "2-digit", minute: "2-digit", second: "2-digit" }
        : { hour: "2-digit", minute: "2-digit" }
    );
  }

  /** How far into the run: "1h 04m", "48m", "2d 3h". */
  function elapsedLabel(seconds) {
    if (seconds == null || !(seconds >= 0)) return "";
    const total = Math.floor(seconds);
    const hours = Math.floor(total / 3600);
    const mins = Math.floor((total % 3600) / 60);
    if (hours >= 24) return `${Math.floor(hours / 24)}d ${hours % 24}h`;
    if (hours) return `${hours}h ${String(mins).padStart(2, "0")}m`;
    return `${mins}m`;
  }

  function audienceShare(catalog, mine, field) {
    return audienceShareField(catalog, mine, field || "watching_now");
  }

  function audienceShareField(catalog, mine, field) {
    const total = (catalog || []).reduce((sum, card) => sum + (Number(card[field]) || 0), 0);
    const us = Number(mine) || 0;
    if (total <= 0) return { total: 0, mine: us, percent: null };
    return {
      total,
      mine: us,
      percent: Math.round((10000 * us) / total) / 100,
    };
  }

  function viewerHistogramBuckets() {
    const buckets = [];
    for (let n = 0; n <= 10; n++) buckets.push({ min: n, max: n, label: String(n) });
    return buckets.concat([
      { min: 11, max: 15, label: "11–15" },
      { min: 16, max: 25, label: "16–25" },
      { min: 26, max: 50, label: "26–50" },
      { min: 51, max: 100, label: "51–100" },
      { min: 101, max: 250, label: "101–250" },
      { min: 251, max: 500, label: "251–500" },
      { min: 501, max: 1000, label: "501–1k" },
      { min: 1001, max: 2500, label: "1k–2.5k" },
      { min: 2501, max: Infinity, label: "2.5k+" },
    ]);
  }

  function summarizeByField(details, catalogIn, value, field) {
    const catalog = (catalogIn || []).map((c) => Object.assign({}, c));
    let index = matchIndex(details, catalog);
    const found = index >= 0;
    if (value != null) {
      if (index >= 0) catalog[index][field] = value;
      else {
        catalog.push({
          video_id: details.video_id || 0,
          slug: details.slug,
          url: details.url,
          title: details.title,
          watching_now: 0,
          likes: field === "likes" ? value : details.likes,
          channel_name: details.channel_name,
          channel_url: details.channel_url,
          thumbnail: details.thumbnail,
        });
      }
      catalog.sort(
        (a, b) => (b[field] || 0) - (a[field] || 0) || (a.video_id || 0) - (b.video_id || 0)
      );
      index = matchIndex(details, catalog);
    }
    const rank = index >= 0 ? index + 1 : null;
    const catalogSize = catalog.length;
    const topPercent =
      rank && catalogSize ? Math.round(10000 * (rank / catalogSize)) / 100 : null;
    return {
      catalog,
      rank,
      catalog_size: catalogSize,
      found_in_catalog: found,
      estimated: !found && rank != null,
      top_percent: topPercent,
      neighbors: index >= 0 ? neighbors(catalog, index) : [],
    };
  }

  function viewerHistogram(catalog, value, field) {
    field = field || "watching_now";
    const buckets = viewerHistogramBuckets();
    const counts = buckets.map(() => 0);
    const list = catalog || [];
    for (const card of list) {
      const v = Math.max(0, Number(card[field]) || 0);
      const i = buckets.findIndex((b) => v >= b.min && v <= b.max);
      if (i >= 0) counts[i] += 1;
    }
    const total = list.length;
    const you = value == null || Number.isNaN(Number(value)) ? null : Math.max(0, Number(value));
    return buckets.map((b, i) => ({
      min: b.min,
      max: b.max,
      label: b.label,
      count: counts[i],
      percent: total ? Math.round((1000 * counts[i]) / total) / 10 : 0,
      isYou: you != null && you >= b.min && you <= b.max,
    }));
  }

  function fmt(n) {
    if (n == null || Number.isNaN(n)) return "—";
    return Number(n).toLocaleString("en-US");
  }

  function fmtShare(p) {
    if (p == null || Number.isNaN(p)) return "—";
    if (p > 0 && p < 0.01) return "<0.01%";
    if (p < 1) return `${p.toFixed(2)}%`;
    if (p < 10) return `${p.toFixed(1)}%`;
    return `${Math.round(p)}%`;
  }

  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  const MARK_SVG = `
    <svg viewBox="0 0 512 512" width="100%" height="100%" role="presentation" focusable="false">
      <g fill="#1a2208">
        <rect x="118" y="286" width="76" height="112" rx="18"/>
        <rect x="218" y="196" width="76" height="202" rx="18"/>
        <rect x="318" y="114" width="76" height="284" rx="18"/>
      </g>
      <circle cx="356" cy="88" r="31" fill="#ff5a36"/>
    </svg>`;

  function uiTemplate(overlay) {
    return `
      <div class="rr ${overlay ? "rr-overlay" : ""}">
        ${overlay ? `<button type="button" class="rr-close" data-rr="close" aria-label="Close">×</button>` : ""}
        <header class="top">
          <div class="brand">
            <span class="mark" aria-hidden="true">${MARK_SVG}</span>
            <div>
              <p class="eyebrow">Rumble Rank <span class="edition">${edition()}</span></p>
              <h1>Rank a livestream</h1>
            </div>
          </div>
          <p class="live-meta" data-rr="liveMeta"></p>
        </header>
        <div class="install" data-rr="install" hidden></div>
        <div class="mode-tabs" data-rr="modeTabs" hidden>
          <button type="button" class="tab-btn active" data-mode="rank">Rank a stream</button>
          <button type="button" class="tab-btn" data-mode="recordings">Recordings</button>
          <button type="button" class="tab-btn" data-mode="climate">Streaming climate</button>
          <button type="button" class="tab-btn" data-mode="channels">Watched channels</button>
        </div>
        <form class="search" data-rr="form">
          <label for="rr-url">Stream URL</label>
          <div class="row">
            <input id="rr-url" data-rr="url" type="url" autocomplete="off" spellcheck="false"
              placeholder="https://rumble.com/v… or an embed URL" required>
            <button type="submit" data-rr="go">Rank it</button>
            <button type="button" class="ghost" data-rr="refetch" disabled>Refetch</button>
          </div>
          <p class="hint">Reads Rumble’s public live listing and the watching-now service. No API key. <span data-rr="stamp"></span></p>
          <label class="auto">
            <input type="checkbox" data-rr="auto">
            <span>Auto-refresh every</span>
            <select data-rr="autoEvery">
              <option value="60000">1 min</option>
              <option value="300000" selected>5 min</option>
              <option value="600000">10 min</option>
            </select>
          </label>
          <label class="auto">
            <input type="checkbox" data-rr="noPicks">
            <span>Rank without Editor Picks</span>
          </label>
          <label class="auto">
            <input type="checkbox" data-rr="publish" checked>
            <span>Publish to local API</span>
            <span class="api-dot" data-rr="apiDot" title="Local API"></span>
            <span data-rr="apiLabel">offline</span>
          </label>
        </form>
        <section class="recordings" data-rr="recordingsWrap" hidden>
          <div class="charts-head">
            <h3>Recordings</h3>
            <p data-rr="recordingsNote"></p>
          </div>
          <div class="recording-tools" data-rr="recordingTools" hidden>
            <input
              type="search"
              class="recording-search"
              data-rr="recordingSearch"
              placeholder="Search title, channel or category"
              autocomplete="off"
              spellcheck="false"
            >
            <div class="tabs" data-rr="recordingFilters">
              ${RECORDING_FILTERS.map(
                (f) =>
                  `<button type="button" class="tab-btn${
                    f.key === "all" ? " active" : ""
                  }" data-filter="${f.key}">${f.label}</button>`
              ).join("")}
            </div>
            <label class="recording-pick">
              <span>Account</span>
              <select data-rr="recordingChannel">
                <option value="">All accounts</option>
              </select>
            </label>
            <label class="recording-pick">
              <span>Sort</span>
              <select data-rr="recordingSort">
                ${RECORDING_SORTS.map(
                  (o) => `<option value="${o.key}">${o.label}</option>`
                ).join("")}
              </select>
            </label>
          </div>
          <ol class="recording-list" data-rr="recordingList"></ol>
          <div class="recording-pager" data-rr="recordingPager" hidden>
            <button type="button" class="text-btn" data-page="prev">&larr; Newer</button>
            <span data-rr="recordingPageLabel"></span>
            <button type="button" class="text-btn" data-page="next">Older &rarr;</button>
          </div>
        </section>
        <section class="climate" data-rr="climateWrap" hidden>
          <div class="charts-head">
            <h3>Streaming climate</h3>
            <p data-rr="climateNote"></p>
          </div>
          <div class="history-controls">
            <div class="history-ranges" data-rr="climateRange"></div>
            <details class="metric-picker" data-rr="climateMetrics">
              <summary>Metrics</summary>
              <div class="metric-list" data-rr="climateMetricList"></div>
            </details>
          </div>
          <div class="history-chart" data-rr="climateChart"></div>
          <div class="chart-stack" data-rr="climateBars"></div>
        </section>
        <section class="channels" data-rr="channelsWrap" hidden>
          <div class="charts-head">
            <h3>Watched channels</h3>
            <p data-rr="channelsNote"></p>
          </div>
          <form class="channel-add" data-rr="channelForm">
            <input data-rr="channelUrl" type="text" autocomplete="off" spellcheck="false"
              placeholder="https://rumble.com/c/ChannelName">
            <button type="submit">Watch</button>
          </form>
          <ol class="recording-list" data-rr="channelList"></ol>
        </section>
        <div class="progress" data-rr="progress" hidden>
          <div class="progress-track">
            <div class="progress-fill" data-rr="progressFill"></div>
          </div>
          <p class="progress-label" data-rr="progressLabel">Loading…</p>
        </div>
        <p class="status" data-rr="status" hidden></p>
        <section class="result" data-rr="result" hidden>
          <article class="hero">
            <img data-rr="thumb" alt="" referrerpolicy="no-referrer" hidden>
            <div class="hero-copy">
              <p class="kicker" data-rr="kicker">LIVE</p>
              <h2 data-rr="title"></h2>
              <p class="byline" data-rr="byline"></p>
              <p class="cats" data-rr="cats"></p>
            </div>
            <div class="score-row" data-rr="scores"></div>
          </article>
          <p class="estimate-note" data-rr="estimate" hidden></p>
          <ul class="stats" data-rr="stats"></ul>
          <section class="chat-live" data-rr="chatWrap" hidden>
            <div class="chat-head">
              <h3>Chat activity</h3>
              <p data-rr="chatNote"></p>
            </div>
            <ul class="stats" data-rr="chatStats"></ul>
          </section>
          <section class="charts">
            <div class="charts-head">
              <h3>Viewer and like mix</h3>
              <p>Share of live streams at each watching or like count. Your bucket is the bright bar. Like charts are category-only.</p>
            </div>
            <div class="chart-stack" data-rr="charts"></div>
          </section>
          <div class="board-wrap">
            <div class="board-head">
              <div>
                <h3>Around this stream</h3>
                <div class="board-tabs" data-rr="tabs"></div>
              </div>
              <button type="button" class="text-btn" data-rr="toggleAll">Show full leaderboard</button>
            </div>
            <ol class="board" data-rr="board"></ol>
          </div>
        </section>
        <section class="history" data-rr="historyWrap" hidden>
          <div class="charts-head">
            <div>
              <h3 data-rr="historyTitle">Over this stream</h3>
              <p data-rr="historyNote"></p>
            </div>
            <button type="button" class="text-btn" data-rr="historyRank" hidden>Rank it now</button>
          </div>
          <div class="history-controls">
            <div class="history-ranges" data-rr="historyRange"></div>
            <div class="history-tools">
              <details class="metric-picker" data-rr="historyMetrics">
                <summary>Metrics</summary>
                <div class="metric-list" data-rr="historyMetricList"></div>
              </details>
              <details class="metric-picker" data-rr="historyExport" hidden>
                <summary>Export</summary>
                <div class="metric-list">
                  <a class="metric-item" data-rr="exportCsv" download>Whole run as CSV</a>
                  <a class="metric-item" data-rr="exportJson" download>Whole run as JSON</a>
                  <a class="metric-item" data-rr="exportView" download>This view as CSV</a>
                </div>
              </details>
            </div>
          </div>
          <div class="history-chart" data-rr="historyChart"></div>
        </section>
        <footer>
          <p>Official Live Stream API is creator-only (<code>/-livestream-api/get-data</code>). Global rank uses <code>/browse/live</code>; category rank uses <code>/category/…</code> live grids.</p>
          <p>On a Rumble tab, use the <a data-rr="bookmark" href="#">Rank on Rumble</a> bookmarklet.</p>
          <p class="version" data-rr="version">Rumble Rank ${edition()} v${VERSION} — not affiliated with Rumble.</p>
        </footer>
      </div>`;
  }

  function bindUI(root, opts) {
    const $ = (name) => root.querySelector(`[data-rr="${name}"]`);
    const form = $("form");
    const urlInput = $("url");
    const go = $("go");
    const refetch = $("refetch");
    const stamp = $("stamp");
    const statusEl = $("status");
    const resultEl = $("result");
    const boardEl = $("board");
    const toggleAll = $("toggleAll");
    const liveMeta = $("liveMeta");
    const install = $("install");
    const autoBox = $("auto");
    const autoEvery = $("autoEvery");
    const publishBox = $("publish");
    const noPicksBox = $("noPicks");
    const chatWrap = $("chatWrap");
    const historyWrap = $("historyWrap");
    const modeTabs = $("modeTabs");
    const recordingsWrap = $("recordingsWrap");
    const climateWrap = $("climateWrap");
    const channelsWrap = $("channelsWrap");
    const apiDot = $("apiDot");
    const apiLabel = $("apiLabel");
    let rawPayload = null;
    let lastPayload = null;
    let showAll = false;
    let boardKey = "global";
    let ranking = false;
    let autoTimer = null;
    let nextAutoAt = null;
    let chatTimer = null;
    let historyTimer = null;
    let historyMinutes = 0;
    let readingHistory = false;
    let pendingHistory = null;
    let historyMetrics = null;
    let lastHistory = null;
    /* null = follow the stream being tracked; otherwise the recording being
     * read, which has no rank payload behind it. */
    let historyView = null;
    let recordings = null;
    let recordingQuery = "";
    let recordingFilter = "all";
    let recordingChannel = "";
    let recordingSort = "recent";
    let recordingPage = 1;
    let mode = "rank";
    let climateTimer = null;
    let climateMinutes = 360;
    let climateMetrics = null;
    let lastClimate = null;

    function storageGet(key, fallback) {
      try {
        const v = localStorage.getItem(key);
        return v == null ? fallback : v;
      } catch {
        return fallback;
      }
    }

    function storageSet(key, value) {
      try {
        localStorage.setItem(key, value);
      } catch {
        /* ignore */
      }
    }

    function currentUrl() {
      return (
        (urlInput && urlInput.value.trim()) ||
        (lastPayload && lastPayload.stream && lastPayload.stream.url) ||
        ""
      );
    }

    function stopAuto() {
      if (autoTimer) {
        clearTimeout(autoTimer);
        autoTimer = null;
      }
      nextAutoAt = null;
    }

    function scheduleAuto() {
      stopAuto();
      if (!autoBox || !autoBox.checked) return;
      const ms = Number(autoEvery && autoEvery.value) || 300000;
      nextAutoAt = Date.now() + ms;
      autoTimer = setTimeout(() => {
        const url = currentUrl();
        if (url && !ranking) runRank(url, "full");
        else scheduleAuto();
      }, ms);
      if (lastPayload) renderMeta(lastPayload.catalog_size, lastPayload.fetched_at);
    }

    /* kind "note" for something worth saying that is not a failure — the
     * default styling is an error box. */
    function showStatus(msg, kind) {
      statusEl.hidden = !msg;
      statusEl.textContent = msg || "";
      statusEl.classList.toggle("note", kind === "note");
    }

    function setProgress(info) {
      const wrap = $("progress");
      const fill = $("progressFill");
      const label = $("progressLabel");
      if (!wrap || !fill || !label) return;
      if (!info || info.phase === "done") {
        wrap.hidden = true;
        wrap.classList.remove("indeterminate");
        fill.style.width = "100%";
        return;
      }
      wrap.hidden = false;
      label.textContent = info.label || "Loading…";
      if (info.percent == null) {
        wrap.classList.add("indeterminate");
        fill.style.width = "35%";
      } else {
        wrap.classList.remove("indeterminate");
        fill.style.width = `${Math.max(4, Math.min(100, info.percent))}%`;
      }
    }

    function setApiStatus(ok) {
      if (apiDot) apiDot.classList.toggle("on", !!ok);
      if (apiLabel) apiLabel.textContent = ok ? "connected" : "offline";
    }

    async function pingApi() {
      try {
        const res = await fetch(`${localApiBase()}/api/health`);
        setApiStatus(res.ok);
        if (res.ok) showBuild();
        return res.ok;
      } catch {
        setApiStatus(false);
        return false;
      }
    }

    /* The page only knows its release number. The server knows which commit it
     * was built from (git describe, stamped at package time), so ask it once
     * and put that in the footer — it is what a bug report needs. */
    async function showBuild() {
      const line = $("version");
      if (!line || line.dataset.build) return;
      try {
        const res = await fetch(`${localApiBase()}/api/version`);
        if (!res.ok) return;
        const info = await res.json();
        if (!info.build || info.build === info.version) return;
        line.dataset.build = info.build;
        line.textContent = `Rumble Rank ${edition()} v${VERSION} · build ${info.build} — not affiliated with Rumble.`;
      } catch {
        /* no server, or an older one without build info — leave the line be */
      }
    }

    async function publishSnapshot(data) {
      if (publishBox && !publishBox.checked) return;
      try {
        const res = await fetch(`${localApiBase()}/api/ingest`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(data),
        });
        setApiStatus(res.ok);
      } catch {
        setApiStatus(false);
      }
    }

    function renderMeta(count, fetchedAt) {
      liveMeta.textContent = count
        ? `${fmt(count)} streams live on Rumble right now`
        : canReadCatalog()
          ? "Scanning the live catalog…"
          : "Catalog needs the bookmarklet or extension";
      if (stamp) {
        const parts = [];
        if (fetchedAt) parts.push(`Updated ${new Date(fetchedAt * 1000).toLocaleTimeString()}`);
        if (autoBox && autoBox.checked && nextAutoAt) {
          parts.push(`next ${new Date(nextAutoAt).toLocaleTimeString()}`);
        }
        stamp.textContent = parts.join(" · ");
      }
    }

    function rowHtml(row, keys) {
      const thumb = row.thumbnail
        ? `<img src="${row.thumbnail}" alt="" referrerpolicy="no-referrer">`
        : `<span class="thumb-gap"></span>`;
      const crown = isEditorPick(row, keys)
        ? `<span class="crown" title="Editor Pick" role="img" aria-label="Editor Pick">👑</span> `
        : "";
      return `<li class="${row.is_target ? "target" : ""}">
        <span class="pos">#${row.rank}</span>
        ${thumb}
        <a class="who" href="${row.url || "#"}" target="_blank" rel="noopener">
          <strong>${escapeHtml(row.title || "Untitled")}</strong>
          <span>${crown}${escapeHtml(row.channel_name || "Unknown channel")}</span>
        </a>
        <span class="metrics">
          <span class="viewers">${fmt(row.watching_now)}</span>
          ${row.likes != null ? `<span class="likes">${fmt(row.likes)} likes</span>` : ""}
        </span>
      </li>`;
    }

    function boardSource(data, key) {
      if (key === "global") {
        return {
          label: "Global",
          neighbors: data.neighbors,
          catalog: data.catalog,
        };
      }
      if (key === "picks" && data.editor_picks && data.editor_picks.ranked) {
        return {
          label: "Editor Picks",
          neighbors: data.editor_picks.ranked.neighbors,
          catalog: data.editor_picks.ranked.catalog,
        };
      }
      const cat = (data.category_ranks || []).find((c) => c.slug === key);
      if (!cat) return { label: key, neighbors: [], catalog: [] };
      return { label: cat.label, neighbors: cat.neighbors, catalog: cat.catalog };
    }

    function boardItems(data) {
      const items = [{ key: "global", label: "Global" }].concat(
        (data.category_ranks || []).map((c) => ({ key: c.slug, label: c.label }))
      );
      if (data.editor_picks && data.editor_picks.total_live) {
        items.push({ key: "picks", label: "Editor Picks" });
      }
      return items;
    }

    /* boardKey holds what the user picked; a payload that happens to be missing
     * that board (a quick refresh with no Editor Picks, say) falls back to Global
     * for this render only, so the choice comes back when the board does. */
    function activeBoardKey(data) {
      return boardItems(data).some((t) => t.key === boardKey) ? boardKey : "global";
    }

    function renderTabs(data) {
      const tabs = $("tabs");
      const items = boardItems(data);
      const active = activeBoardKey(data);
      tabs.innerHTML = items
        .map(
          (t) =>
            `<button type="button" class="tab-btn${t.key === active ? " active" : ""}" data-board="${escapeHtml(t.key)}">${escapeHtml(t.label)}</button>`
        )
        .join("");
      tabs.querySelectorAll("[data-board]").forEach((btn) => {
        btn.addEventListener("click", () => {
          boardKey = btn.getAttribute("data-board");
          showAll = false;
          renderTabs(data);
          renderBoard(data);
        });
      });
    }

    function renderBoard(data) {
      const src = boardSource(data, activeBoardKey(data));
      let rows = src.neighbors || [];
      if (showAll && src.catalog) {
        rows = src.catalog.map((row, i) =>
          Object.assign({}, row, {
            rank: i + 1,
            is_target:
              (data.stream.video_id && row.video_id === data.stream.video_id) ||
              (data.stream.slug && row.slug === data.stream.slug),
          })
        );
      }
      const keys = pickKeys(data);
      boardEl.innerHTML =
        rows.map((row) => rowHtml(row, keys)).join("") || "<li>No nearby streams.</li>";
      toggleAll.textContent = showAll ? "Show neighborhood" : "Show full leaderboard";
    }

    function rankLabel(rank, estimated) {
      if (!rank) return "—";
      return estimated ? `~#${rank}` : `#${rank}`;
    }

    function renderScores(data) {
      const blocks = [
        {
          label: data.estimated ? "Global · est." : "Global",
          rank: data.rank,
          of: data.catalog_size,
          top: data.top_percent,
          estimated: !!data.estimated,
          share: data.viewer_share,
        },
      ].concat(
        (data.category_ranks || []).map((c) => ({
          label: c.estimated ? `${c.label} · est.` : c.label,
          rank: c.rank,
          of: c.catalog_size,
          top: c.top_percent,
          estimated: !!c.estimated,
          share: c.viewer_share,
          likeRank: c.like_rank,
          likeOf: c.like_catalog_size,
          likeEstimated: !!c.like_estimated,
          likeShare: c.like_share,
        }))
      );
      const picks = data.editor_picks;
      if (picks && picks.others != null) {
        blocks.push({
          label: picks.listed ? "Editor Pick" : "vs Editor Picks",
          rank: picks.listed && picks.ranked ? picks.ranked.rank : null,
          of: picks.total_live,
          top: picks.listed && picks.ranked ? picks.ranked.top_percent : null,
          estimated: false,
          better: picks.beaten,
          betterOf: picks.others,
        });
      }
      $("scores").innerHTML = blocks
        .map(
          (b) => `<div class="score${b.estimated ? " estimated" : ""}">
            <p class="score-label">${escapeHtml(b.label)}</p>
            <p class="score-num">${
              b.rank
                ? rankLabel(b.rank, b.estimated)
                : b.better != null
                  ? fmt(b.better)
                  : "—"
            }</p>
            <p class="score-of">${
              b.rank
                ? b.estimated
                  ? `of ${fmt(b.of)} live · not on the list yet`
                  : /* A restored snapshot may predate a field, so never
                     * interpolate a percentage that is not there. */
                    `of ${fmt(b.of)} live${b.top != null ? ` · top ${b.top}%` : ""}`
                : b.better != null
                  ? `of ${fmt(b.betterOf)} live Editor Picks`
                  : "not listed"
            }</p>
            ${
              b.better != null && b.rank
                ? `<p class="score-of">better than ${fmt(b.better)} of ${fmt(b.betterOf)} live picks</p>`
                : ""
            }
            ${
              b.share && b.share.percent != null
                ? `<p class="score-of">${fmtShare(b.share.percent)} of ${fmt(b.share.total)} viewers</p>`
                : ""
            }
            ${
              b.likeRank
                ? `<p class="score-of">${b.likeEstimated ? "likes est. " : "likes "}${rankLabel(b.likeRank, b.likeEstimated)} of ${fmt(b.likeOf)}${
                    b.likeShare && b.likeShare.percent != null
                      ? ` · ${fmtShare(b.likeShare.percent)} of likes`
                      : ""
                  }</p>`
                : ""
            }
          </div>`
        )
        .join("");
    }

    function renderEstimateNote(data) {
      const note = $("estimate");
      if (!note) return;
      const bits = [];
      if (data.excludes_editor_picks) {
        const gone = (rawPayload && rawPayload.editor_picks && rawPayload.editor_picks.total_live) || 0;
        bits.push(
          `Editor Picks excluded — every rank, count and share below is computed without the ${fmt(gone)} promoted streams that are live.`
        );
      }
      if (data.estimated) {
        bits.push(
          `Not on /browse/live yet. Global rank ~#${data.rank} of ${fmt(data.catalog_size)} from ${fmt(data.viewers)} watching.`
        );
      }
      for (const c of data.category_ranks || []) {
        if (c.estimated && c.rank) {
          bits.push(
            `Not on ${c.label} live yet. Estimated ~#${c.rank} of ${fmt(c.catalog_size)}.`
          );
        }
      }
      note.hidden = !bits.length;
      note.textContent = bits.join(" ");
    }

    function renderStats(data) {
      const items = [
        ["Watching now", fmt(data.viewers)],
        [
          "Of all viewers",
          data.viewer_share && data.viewer_share.percent != null
            ? fmtShare(data.viewer_share.percent)
            : "—",
        ],
        ["Likes", fmt(data.stream && data.stream.likes)],
        [
          data.estimated ? "Global (est.)" : "Global",
          data.rank ? `${rankLabel(data.rank, data.estimated)} / ${fmt(data.catalog_size)}` : "—",
        ],
      ];
      for (const c of data.category_ranks || []) {
        items.push([
          c.estimated ? `${c.label} (est.)` : c.label,
          c.rank ? `${rankLabel(c.rank, c.estimated)} / ${fmt(c.catalog_size)}` : "—",
        ]);
        if (c.viewer_share && c.viewer_share.percent != null) {
          items.push([`Of ${c.label} viewers`, fmtShare(c.viewer_share.percent)]);
        }
        if (c.like_rank) {
          items.push([
            `${c.label} likes${c.like_estimated ? " (est.)" : ""}`,
            `${rankLabel(c.like_rank, c.like_estimated)} / ${fmt(c.like_catalog_size)}`,
          ]);
        }
      }
      if (data.editor_picks && data.editor_picks.others != null) {
        items.push([
          "Better than Editor Picks",
          `${fmt(data.editor_picks.beaten)} / ${fmt(data.editor_picks.others)} live`,
        ]);
      }
      $("stats").innerHTML = items
        .map(
          ([label, value]) =>
            `<li><span class="label">${label}</span><span class="value">${value}</span></li>`
        )
        .join("");
    }

    function chartHtml(title, catalog, value, field, unit) {
      field = field || "watching_now";
      unit = unit || "viewers";
      const bins = viewerHistogram(catalog || [], value, field);
      const peak = Math.max(1, ...bins.map((b) => b.percent));
      const you = bins.find((b) => b.isYou);
      const bars = bins
        .map((b) => {
          const h = Math.max(b.percent ? 6 : 2, Math.round((b.percent / peak) * 108));
          const tip = `${b.label} ${unit}: ${b.count} streams (${b.percent}%)`;
          return `<div class="chart-col${b.isYou ? " you" : ""}" title="${escapeHtml(tip)}">
            <span class="chart-pct">${
              b.count
                ? `<span class="chart-n">${fmt(b.count)}</span><span class="chart-p">${b.percent}%</span>`
                : ""
            }</span>
            <span class="chart-bar-slot"><span class="chart-bar" style="height:${h}px"></span></span>
            <span class="chart-x">${escapeHtml(b.label)}</span>
          </div>`;
        })
        .join("");
      const stand = you
        ? `This stream (${fmt(value)} ${unit}) sits with ${fmt(you.count)} streams (${you.percent}%) at ${you.label} ${unit}.`
        : "This stream is not in the plotted catalog.";
      return `<figure class="chart">
        <figcaption>
          <strong>${escapeHtml(title)}</strong>
          <span>${fmt((catalog || []).length)} live</span>
        </figcaption>
        <div class="chart-plot" aria-label="${escapeHtml(title)} distribution">${bars}</div>
        <p class="chart-stand">${escapeHtml(stand)}</p>
      </figure>`;
    }

    function renderCharts(data) {
      const host = $("charts");
      if (!host) return;
      const groups = [
        `<div class="chart-grid">${chartHtml("Global · watching", data.catalog, data.viewers, "watching_now", "viewers")}</div>`,
      ];
      for (const c of data.category_ranks || []) {
        groups.push(`<div class="chart-grid">
          ${chartHtml(`${c.label} · watching`, c.catalog, data.viewers, "watching_now", "viewers")}
          ${chartHtml(`${c.label} · likes`, c.catalog, c.likes, "likes", "likes")}
        </div>`);
      }
      host.innerHTML = groups.join("");
    }

    /* What the user is looking at: the scan as fetched, or the same scan with
     * promoted streams filtered out and every number recomputed. rawPayload
     * always holds the unfiltered scan, so the toggle re-renders without a
     * refetch and the local API keeps publishing real ranks. */
    function viewOf(data) {
      if (!data) return data;
      return noPicksBox && noPicksBox.checked ? withoutEditorPicks(data) : data;
    }

    /* Chat activity comes from the local server, not from here: Rumble's chat
     * SSE endpoint answers 403 to any Origin that is not rumble.com, so the
     * connection is held in server.py and this just reads the running tally. */
    const CHAT_POLL_MS = 10_000;
    /* Lite has no server to ask, and Full may not be running yet, so a failed
     * read backs off instead of retrying at full rate forever. A success drops
     * straight back to the live cadence. */
    const CHAT_POLL_MAX_MS = 60_000;
    let chatEvery = CHAT_POLL_MS;

    function stopChatPolling() {
      if (chatTimer) {
        clearTimeout(chatTimer);
        chatTimer = null;
      }
    }

    function startChatPolling() {
      stopChatPolling();
      if (!chatWrap) return;
      chatEvery = CHAT_POLL_MS;
      pollChat();
    }

    async function pollChat() {
      if (!chatWrap) return;
      let stats = null;
      let reachable = false;
      try {
        const res = await fetch(`${localApiBase()}/api/chat`);
        reachable = true;
        if (res.ok) stats = await res.json();
        else if (res.status !== 404) throw new Error(`HTTP ${res.status}`);
      } catch {
        stats = null;
      }
      chatEvery = reachable
        ? CHAT_POLL_MS
        : Math.min(CHAT_POLL_MAX_MS, chatEvery * 2);
      renderChat(stats);
      chatTimer = setTimeout(pollChat, chatEvery);
    }

    function renderChat(stats) {
      if (!chatWrap) return;
      const host = $("chatStats");
      const note = $("chatNote");
      const publishing = !publishBox || publishBox.checked;
      if (!stats) {
        /* No server, or it has not been told which stream to follow yet. Worth
         * saying out loud in the extension and bookmarklet, where chat cannot
         * be measured at all. */
        chatWrap.hidden = !publishing || !lastPayload;
        if (!chatWrap.hidden) {
          host.innerHTML = "";
          note.textContent = isFull()
            ? "Waiting for the local server to pick up this stream…"
            : "Chat activity is a Full feature — Rumble's chat feed refuses browser connections from anywhere but rumble.com, so it needs the local app holding the connection.";
        }
        return;
      }
      chatWrap.hidden = false;
      const mins = Math.round((stats.window_seconds || 300) / 60);
      const items = [
        [`Active chatters · ${mins} min`, fmt(stats.active_chatters)],
        ["Chat engagement", fmtShare(stats.engagement_percent)],
        ["Messages / min", String(stats.messages_per_minute ?? 0)],
        [
          "Chatters this session",
          `${fmt(stats.session_chatters)} · ${fmt(stats.session_messages)} msgs`,
        ],
      ];
      host.innerHTML = items
        .map(
          ([label, value]) =>
            `<li><span class="label">${escapeHtml(label)}</span><span class="value">${escapeHtml(value)}</span></li>`
        )
        .join("");
      const bits = [];
      if (stats.error) bits.push(`Chat feed: ${stats.error}. Retrying.`);
      else if (!stats.connected) bits.push("Connecting to the chat feed…");
      if (stats.warming_up) {
        bits.push(
          `Filling the ${mins}-minute window — tracking for ${Math.round(stats.tracked_seconds || 0)}s so far.`
        );
      }
      if (!bits.length && stats.last_message_at) {
        bits.push(`Last message ${new Date(stats.last_message_at).toLocaleTimeString()}.`);
      }
      note.textContent = bits.join(" ");
    }

    /* The stream's own timeline, drawn from what the server has been sampling.
     * Viewers are dense (every 30s, with or without a browser open); rank is
     * sparse because it costs a catalog walk, so it is drawn as marked points
     * on its own inverted scale — #1 at the top, where being first belongs. */
    const HISTORY_POLL_MS = 30_000;
    const HISTORY_RANGES = [
      { label: "15m", minutes: 15 },
      { label: "1h", minutes: 60 },
      { label: "6h", minutes: 360 },
      { label: "12h", minutes: 720 },
      { label: "24h", minutes: 1440 },
      { label: "All", minutes: 0 },
    ];

    function stopHistoryPolling() {
      if (historyTimer) {
        clearTimeout(historyTimer);
        historyTimer = null;
      }
    }

    function startHistoryPolling() {
      stopHistoryPolling();
      if (!historyWrap) return;
      readingHistory = false;
      pendingHistory = null;
      pollHistory();
    }

    async function pollHistory() {
      if (!historyWrap) return;
      let series = null;
      try {
        const id = historyVideoId();
        /* A day of samples is 2,880 points; give a long window more of them. */
        const cap = historyMinutes >= 720 ? 1200 : 400;
        const query = `points=${cap}${historyMinutes ? `&minutes=${historyMinutes}` : ""}${id ? `&video_id=${id}` : ""}`;
        const res = await fetch(`${localApiBase()}/api/history?${query}`);
        if (res.ok) series = await res.json();
      } catch {
        series = null;
      }
      renderHistory(series);
      /* A finished recording will not change; re-arming would leak a timer per
       * selection and ask the server the same question forever. One still
       * being written to is a different matter. */
      if (followingTracked() || (historyView && historyView.recording)) {
        historyTimer = setTimeout(pollHistory, HISTORY_POLL_MS);
      }
    }

    function enabledMetrics() {
      if (historyMetrics) return historyMetrics;
      const saved = storageGet("rr-history-metrics", "");
      historyMetrics = saved ? saved.split(",").filter(Boolean) : HISTORY_DEFAULT.slice();
      return historyMetrics;
    }

    function historyScales() {
      const saved = storageGet("rr-history-scales", null);
      if (saved == null) return Object.assign({}, HISTORY_SCALE_DEFAULT);
      const on = saved.split(",").filter(Boolean);
      const out = {};
      for (const toggle of HISTORY_SCALE_TOGGLES) out[toggle.key] = on.indexOf(toggle.key) >= 0;
      return out;
    }

    function setScales(scales) {
      storageSet(
        "rr-history-scales",
        HISTORY_SCALE_TOGGLES.filter((t) => scales[t.key]).map((t) => t.key).join(",")
      );
    }

    function setMetrics(keys) {
      historyMetrics = keys;
      storageSet("rr-history-metrics", keys.join(","));
    }

    /* Built from what the series actually carries, so a stream with no chat or
     * no second category does not offer lines that would come back empty. */
    function renderMetricPicker(points) {
      const host = $("historyMetricList");
      const picker = $("historyMetrics");
      if (!host || !picker) return;
      const available = availableMetrics(
        points,
        categoryLabels(),
        categoryContext(points, categoryLabels(), currentPrimarySlug())
      );
      if (!available.length) {
        picker.hidden = true;
        return;
      }
      picker.hidden = false;
      const on = enabledMetrics();
      /* Rebuild only when the offered metrics actually change. Otherwise every
       * 30s poll — and every toggle — would replace the checkboxes under a
       * cursor that is in the middle of using them. */
      const signature = available.map((meta) => meta.key).join(",");
      if (host.dataset.keys === signature) {
        /* Metric boxes only. The scale toggles carry no metric key, so syncing
         * them against the metric list would switch all three off on every
         * redraw — including the 30s poll. */
        host.querySelectorAll("input[type=checkbox]:not([data-scale])").forEach((box) => {
          box.checked = on.indexOf(box.value) >= 0;
        });
        const current = historyScales();
        host.querySelectorAll("input[data-scale]").forEach((box) => {
          box.checked = !!current[box.getAttribute("data-scale")];
        });
        return;
      }
      host.dataset.keys = signature;
      const scales = historyScales();
      host.innerHTML =
        available
        .map(
          (meta) =>
            `<label class="metric-item"><input type="checkbox" value="${escapeHtml(meta.key)}"${
              on.indexOf(meta.key) >= 0 ? " checked" : ""
            }><span class="key" style="background:${meta.color}"></span>${escapeHtml(meta.label)}</label>`
        )
          .join("") +
        `<p class="metric-heading">Scales</p>` +
        HISTORY_SCALE_TOGGLES.map(
          (toggle) =>
            `<label class="metric-item"><input type="checkbox" data-scale="${toggle.key}"${
              scales[toggle.key] ? " checked" : ""
            }><span>${escapeHtml(toggle.label)}</span></label>`
        ).join("");
      host.querySelectorAll("input[data-scale]").forEach((box) => {
        box.addEventListener("change", () => {
          const next = {};
          host.querySelectorAll("input[data-scale]").forEach((b) => {
            next[b.getAttribute("data-scale")] = b.checked;
          });
          setScales(next);
          redrawHistory();
        });
      });
      host.querySelectorAll("input[type=checkbox]:not([data-scale])").forEach((box) => {
        box.addEventListener("change", () => {
          const keys = [...host.querySelectorAll("input[type=checkbox]:not([data-scale]):checked")].map(
            (b) => b.value
          );
          /* Never leave an empty chart — the last line stays lit. */
          if (!keys.length) {
            box.checked = true;
            return;
          }
          setMetrics(keys);
          redrawHistory();
        });
      });
    }

    /* Redraw from the series in hand — a scale or metric change needs no fetch. */
    function redrawHistory() {
      readingHistory = false;
      const held = pendingHistory || lastHistory;
      pendingHistory = null;
      if (held) renderHistory(held);
    }

    /* The server reports when the stream went live; a rank we already hold
     * knows too. Either way it is only meaningful for the stream on screen. */
    function historyVideoId() {
      if (historyView) return historyView.video_id;
      return (lastPayload && lastPayload.stream && lastPayload.stream.video_id) || null;
    }

    function followingTracked() {
      return !historyView;
    }

    /* slug -> the label Rumble shows. From the rank in hand while following the
     * tracked stream; from what the recording remembers otherwise. */
    function categoryLabels() {
      if (historyView) {
        return (lastHistory && lastHistory.stream && lastHistory.stream.categories) || {};
      }
      const out = {};
      for (const cat of (lastPayload && lastPayload.category_ranks) || []) {
        if (cat.slug) out[cat.slug] = cat.label || cat.slug;
      }
      return out;
    }

    function currentPrimarySlug() {
      if (historyView) {
        return primarySlugFromPoints((lastHistory && lastHistory.points) || []);
      }
      const cats = (lastPayload && lastPayload.category_ranks) || [];
      const primary = cats.find((cat) => cat.role === "primary");
      return (primary && primary.slug) || null;
    }

    function historyStart(series) {
      const fromServer = series && series.started_at;
      if (fromServer) return fromServer;
      if (!followingTracked()) return null;
      const watching = lastPayload && lastPayload.watching;
      return (watching && watching.streamed_on_ts) || null;
    }

    /* --- streaming climate ------------------------------------------------
     * The weather comes from the same catalog walk that ranks recordings, so
     * this is a read of something already being written. It moves at that
     * cadence, not the 30s one. */
    const CLIMATE_POLL_MS = 60_000;
    const CLIMATE_RANGES = [
      { label: "1h", minutes: 60 },
      { label: "6h", minutes: 360 },
      { label: "24h", minutes: 1440 },
      { label: "All", minutes: 0 },
    ];

    function enabledClimateMetrics() {
      if (climateMetrics) return climateMetrics;
      const saved = storageGet("rr-climate-metrics", "");
      climateMetrics = saved ? saved.split(",").filter(Boolean) : CLIMATE_DEFAULT.slice();
      return climateMetrics;
    }

    function stopClimatePolling() {
      if (climateTimer) {
        clearTimeout(climateTimer);
        climateTimer = null;
      }
    }

    async function pollClimate() {
      if (!climateWrap) return;
      let series = null;
      try {
        const query = `points=600${climateMinutes ? `&minutes=${climateMinutes}` : ""}`;
        const res = await fetch(`${localApiBase()}/api/climate?${query}`);
        if (res.ok) series = await res.json();
      } catch {
        series = null;
      }
      lastClimate = series;
      renderClimate(series);
      if (mode === "climate") climateTimer = setTimeout(pollClimate, CLIMATE_POLL_MS);
    }

    function renderClimate(series) {
      if (!climateWrap) return;
      const note = $("climateNote");
      const chart = $("climateChart");
      const bars = $("climateBars");
      if (!series || !(series.points || []).length) {
        chart.innerHTML = "";
        bars.innerHTML = "";
        note.textContent = isFull()
          ? "Nothing measured yet — the first reading lands with the next catalog walk."
          : "The climate is a Full feature: it comes from the local app walking the live catalog.";
        return;
      }
      renderClimateRanges();
      renderClimateMetrics(series.points);
      chart.innerHTML = historySvg(
        series.points,
        null,
        enabledClimateMetrics(),
        {},
        historyScales(),
        null,
        CLIMATE_METRICS
      );
      bars.innerHTML = climateBarsHtml(series);
      note.textContent = climateCaption(series);
    }

    function renderClimateRanges() {
      const host = $("climateRange");
      if (!host || host.dataset.built === "1") return;
      host.dataset.built = "1";
      host.innerHTML = CLIMATE_RANGES.map(
        (r) =>
          `<button type="button" class="tab-btn${r.minutes === climateMinutes ? " active" : ""}" data-climate-minutes="${r.minutes}">${r.label}</button>`
      ).join("");
      host.querySelectorAll("[data-climate-minutes]").forEach((btn) => {
        btn.addEventListener("click", () => {
          climateMinutes = Number(btn.getAttribute("data-climate-minutes")) || 0;
          host.querySelectorAll("[data-climate-minutes]").forEach((other) => {
            other.classList.toggle("active", other === btn);
          });
          pollClimate();
        });
      });
    }

    function renderClimateMetrics(points) {
      const host = $("climateMetricList");
      if (!host) return;
      const available = CLIMATE_METRICS.filter((meta) => points.some((p) => p[meta.key] != null));
      const signature = available.map((meta) => meta.key).join(",");
      const on = enabledClimateMetrics();
      if (host.dataset.keys === signature) {
        host.querySelectorAll("input").forEach((box) => {
          box.checked = on.indexOf(box.value) >= 0;
        });
        return;
      }
      host.dataset.keys = signature;
      host.innerHTML = available
        .map(
          (meta) =>
            `<label class="metric-item"><input type="checkbox" value="${escapeHtml(meta.key)}"${
              on.indexOf(meta.key) >= 0 ? " checked" : ""
            }><span class="key" style="background:${meta.color}"></span>${escapeHtml(meta.label)}</label>`
        )
        .join("");
      host.querySelectorAll("input").forEach((box) => {
        box.addEventListener("change", () => {
          const keys = [...host.querySelectorAll("input:checked")].map((b) => b.value);
          if (!keys.length) {
            box.checked = true;
            return;
          }
          climateMetrics = keys;
          storageSet("rr-climate-metrics", keys.join(","));
          renderClimate(lastClimate);
        });
      });
    }

    /* --- watched channels --------------------------------------------------
     * Watching costs nothing per channel: every walk already says which channel
     * each live stream belongs to, so this is a list to match against, not a
     * thing to poll. */
    async function loadChannels() {
      if (!channelsWrap) return;
      const note = $("channelsNote");
      const list = $("channelList");
      let data = null;
      try {
        const res = await fetch(`${localApiBase()}/api/channels`);
        if (res.ok) data = await res.json();
      } catch {
        data = null;
      }
      if (!data) {
        list.innerHTML = "";
        note.textContent = isFull()
          ? "Could not read the watch list — is the local app still running?"
          : "Watching channels is a Full feature: the local app is what does the watching.";
        return;
      }
      const channels = data.channels || [];
      if (data.watching === false) {
        /* The recorder is what watches. Without it this list does nothing, and
         * a channel that sits at "not seen live yet" through an entire stream
         * is a worse answer than saying so. */
        note.textContent = channels.length
          ? `${fmt(channels.length)} watched, but nothing is watching them — this app was started with --no-headless, which turns recording off.`
          : "Recording is off (--no-headless), so watching a channel would do nothing.";
      } else {
        const every = data.channel_every ? ` · checked every ${elapsedLabel(data.channel_every)}` : "";
        note.textContent = channels.length
          ? `${fmt(channels.length)} watched · their streams record themselves when they go live${every}`
          : "Nothing watched yet. Add a channel and its streams record themselves.";
      }
      list.innerHTML = channels
        .map((entry) => channelRow({ ...entry, watching: data.watching }))
        .join("");
      list.querySelectorAll("[data-unwatch]").forEach((btn) => {
        btn.addEventListener("click", () => unwatchChannel(btn.getAttribute("data-unwatch")));
      });
    }

    function channelRow(entry) {
      const facts = [];
      if (entry.recording_now) facts.push("recording now");
      else if (entry.watching === false) facts.push("nobody is watching for it");
      else if (entry.last_live_at) facts.push(`last live ${clockAt(entry.last_live_at)}`);
      else facts.push("not seen live yet");
      if (entry.last_title) facts.push(entry.last_title);
      const name = entry.name || String(entry.url).split("/").pop();
      return `<li class="${entry.recording_now ? "tracked" : ""}">
        <span class="recording">
          <strong>${escapeHtml(name)}${
            entry.recording_now ? ' <span class="edition">live</span>' : ""
          }</strong>
          <span class="recording-facts">${escapeHtml(facts.join(" · "))}</span>
        </span>
        <a class="text-btn" href="${escapeHtml(entry.url)}" target="_blank" rel="noopener">Open</a>
        <button type="button" class="text-btn" data-unwatch="${escapeHtml(entry.url)}">Unwatch</button>
      </li>`;
    }

    async function watchChannel(url) {
      const note = $("channelsNote");
      try {
        const res = await fetch(`${localApiBase()}/api/channels`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ url }),
        });
        const body = await res.json();
        if (!res.ok) {
          note.textContent = body.error || "That did not look like a channel URL.";
          return false;
        }
      } catch {
        note.textContent = "Could not reach the local app.";
        return false;
      }
      loadChannels();
      return true;
    }

    async function unwatchChannel(url) {
      try {
        await fetch(`${localApiBase()}/api/channels`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ url, remove: true }),
        });
      } catch {
        /* nothing to do — the list reload will show the truth */
      }
      loadChannels();
    }

    /* Two modes on one page: ranking a stream, and reading one that was
     * recorded earlier. Only Full has a server to ask, so Lite never sees the
     * tabs at all. */
    function setMode(next) {
      mode = ["recordings", "climate", "channels"].indexOf(next) >= 0 ? next : "rank";
      if (modeTabs) {
        modeTabs.querySelectorAll("[data-mode]").forEach((btn) => {
          btn.classList.toggle("active", btn.getAttribute("data-mode") === mode);
        });
      }
      const ranking_ = mode === "rank";
      if (form) form.hidden = !ranking_;
      if (recordingsWrap) recordingsWrap.hidden = mode !== "recordings";
      if (climateWrap) climateWrap.hidden = mode !== "climate";
      if (channelsWrap) channelsWrap.hidden = mode !== "channels";
      /* The hero, scores, chat and leaderboard all describe a live rank, which
       * a recording does not have — so they go with the Rank tab. */
      if (resultEl) resultEl.hidden = !ranking_ || !lastPayload;
      /* The timeline belongs to a stream, so it is only on screen for the two
       * tabs that are about one. */
      if (historyWrap && mode !== "rank" && mode !== "recordings") historyWrap.hidden = true;
      if (mode !== "climate") stopClimatePolling();

      if (ranking_) {
        /* Back to the stream being tracked — that is what this tab is about. */
        showTrackedHistory();
      } else if (mode === "recordings") {
        /* The chart stays put if a recording is already open; otherwise there
         * is nothing to draw until one is picked. */
        if (historyWrap && !historyView) historyWrap.hidden = true;
        loadRecordings();
      } else if (mode === "climate") {
        renderClimate(lastClimate);
        pollClimate();
      } else {
        loadChannels();
      }
    }

    async function loadRecordings() {
      if (!recordingsWrap) return;
      const note = $("recordingsNote");
      const list = $("recordingList");
      try {
        const res = await fetch(`${localApiBase()}/api/histories`);
        recordings = res.ok ? await res.json() : null;
      } catch {
        recordings = null;
      }
      if (!recordings) {
        list.innerHTML = "";
        note.textContent = isFull()
          ? "Could not read the recordings — is the local app still running?"
          : "Recordings are a Full feature: the local app is what does the recording.";
        return;
      }
      renderRecordings();
    }

    /* The accounts on offer are whichever ones have recordings, so the list is
     * rebuilt with the data rather than declared with the markup. A chosen
     * account that has since aged out of retention falls back to all of them,
     * rather than filtering to an empty list nobody can see the cause of. */
    function syncChannelOptions(streams) {
      const select = $("recordingChannel");
      if (!select) return;
      const channels = recordingChannels(streams);
      const wanted = `${channels.map((c) => `${c.key}:${c.count}`).join("|")}`;
      if (select.getAttribute("data-built") === wanted) return;
      select.setAttribute("data-built", wanted);
      if (recordingChannel && !channels.some((c) => c.key === recordingChannel)) {
        recordingChannel = "";
      }
      select.innerHTML =
        `<option value="">All accounts</option>` +
        channels
          .map(
            (c) =>
              `<option value="${escapeHtml(c.key)}">${escapeHtml(c.label)} (${fmt(
                c.count
              )})</option>`
          )
          .join("");
      select.value = recordingChannel;
      /* One account with everything under it is not a choice. */
      select.closest(".recording-pick").hidden = channels.length < 2;
    }

    /* Filtering and paging happen here, not on the server: retention keeps at
     * most sixty recordings, so the whole list is already in hand and a
     * keystroke should not cost a round trip. */
    function renderRecordings() {
      if (!recordingsWrap || !recordings) return;
      const note = $("recordingsNote");
      const list = $("recordingList");
      const tools = $("recordingTools");
      const pager = $("recordingPager");
      const streams = recordings.streams || [];
      const matched = sortRecordings(
        filterRecordings(streams, {
          query: recordingQuery,
          filter: recordingFilter,
          channel: recordingChannel,
        }),
        recordingSort
      );
      const page = pageOf(matched, recordingPage);
      recordingPage = page.page;

      /* The search box is only in the way when there is nothing to search. */
      if (tools) tools.hidden = streams.length < 2;
      syncChannelOptions(streams);

      const saved = recordings.persisted ? "" : " · not being saved to disk";
      if (!streams.length) {
        note.textContent = "Nothing recorded yet — rank a stream and its timeline starts here.";
      } else if (!matched.length) {
        /* Say which of the two came up empty, so the way out is obvious. */
        const missing = recordingQuery
          ? `Nothing matches “${recordingQuery}”`
          : recordingFilter === "live"
            ? "Nothing is recording right now"
            : "Nothing here has finished yet";
        note.textContent = `${missing} — ${fmt(streams.length)} recorded in all.`;
      } else if (matched.length < streams.length) {
        note.textContent = `${fmt(matched.length)} of ${fmt(streams.length)} recordings${saved}`;
      } else {
        note.textContent = `${fmt(streams.length)} recorded ${
          streams.length === 1 ? "stream" : "streams"
        }${saved}`;
      }

      list.innerHTML = page.items.map(recordingRow).join("");
      list.querySelectorAll("[data-recording]").forEach((row) => {
        row.addEventListener("click", () => openRecording(row.getAttribute("data-recording")));
      });
      if (pager) {
        pager.hidden = page.pages < 2;
        const label = $("recordingPageLabel");
        if (label) {
          label.textContent = `${fmt(page.first)}–${fmt(page.last)} of ${fmt(page.total)}`;
        }
        pager.querySelector('[data-page="prev"]').disabled = page.page <= 1;
        pager.querySelector('[data-page="next"]').disabled = page.page >= page.pages;
      }
      /* Only what is on screen: asking Rumble about a recording nobody can see
       * is a request spent on nothing. */
      markLiveRecordings(page.items, list);
    }

    /* Say which of these are still going, without asking Rumble about every
     * recording it has ever kept: only the ones sampled recently, newest few
     * first. */
    async function markLiveRecordings(streams, list) {
      const candidates = streams.filter((entry) => maybeStillLive(entry)).slice(0, 8);
      for (const entry of candidates) {
        let live = null;
        try {
          live = await watchingNow(entry.video_id);
        } catch {
          live = null;
        }
        if (!live || !live.is_live) continue;
        entry.live_now = live.num_watching_now;
        const row = list.querySelector(`[data-recording="${entry.video_id}"]`);
        if (!row) continue;
        const badge = row.querySelector(".edition");
        if (badge) badge.textContent = "live";
        else row.querySelector("strong").insertAdjacentHTML("beforeend", ' <span class="edition">live</span>');
        const facts = row.querySelector(".recording-facts");
        if (facts) {
          facts.textContent = `${fmt(live.num_watching_now)} watching now · ${facts.textContent}`;
        }
      }
    }

    function recordingRow(entry) {
      const when = entry.first_at ? new Date(entry.first_at * 1000) : null;
      const day = when
        ? when.toLocaleDateString([], { day: "numeric", month: "short" })
        : "unknown date";
      const facts = [
        /* Being written to right now is the thing worth knowing first. */
        entry.recording ? "recording now" : null,
        entry.recording && entry.from_channel
          ? `from ${String(entry.from_channel).split("/").pop()}`
          : null,
        `${day} ${when ? clockAt(entry.first_at) : ""}`.trim(),
        entry.duration_seconds ? elapsedLabel(entry.duration_seconds) : null,
        entry.peak_viewers != null ? `peak ${fmt(entry.peak_viewers)}` : null,
        entry.best_rank != null ? `best #${fmt(entry.best_rank)}` : null,
        entry.category_switches ? `${entry.category_switches} switches` : null,
      ].filter(Boolean);
      return `<li class="${entry.tracked || entry.recording ? "tracked" : ""}">
        <button type="button" class="recording" data-recording="${escapeHtml(entry.video_id)}">
          <strong>${escapeHtml(recordingLabel(entry))}${
            entry.tracked || entry.recording ? ' <span class="edition">live</span>' : ""
          }</strong>
          <span class="recording-facts">${escapeHtml(facts.join(" · "))}</span>
        </button>
        ${
          entry.url
            ? `<a class="text-btn" href="${escapeHtml(entry.url)}" target="_blank" rel="noopener">Open</a>`
            : ""
        }
      </li>`;
    }

    /* The full page — hero, scores, leaderboard, viewer mix, chat — needs a
     * rank, because none of that is in a recording: the server stores where a
     * stream sits, not the field around it. So this is the one thing that
     * still costs a catalog walk, and it is asked for rather than assumed. */
    async function rankThisStream(entry) {
      const url = recordingUrl(entry);
      if (!url) return false;
      historyView = null;
      rememberHistoryLink(null);
      setMode("rank");
      if (urlInput) urlInput.value = url;
      /* runRank clears the status line as it starts, so say why only once it
       * has, and let the result speak for itself when it lands. */
      const pending = runRank(url, "full");
      showStatus(
        `Ranking ${recordingLabel(entry)} — walking the live catalog for the full picture.`,
        "note"
      );
      await pending;
      if (lastPayload) showStatus("");
      return true;
    }

    async function openRecording(videoId) {
      const entry = ((recordings && recordings.streams) || []).find(
        (row) => String(row.video_id) === String(videoId)
      );
      if (!entry) return;

      /* Already being recorded here: there is nothing to start and nothing to
       * work out — open the timeline it is writing and keep it updating. A
       * full rank would take a minute to tell us what the server already
       * knows. */
      if (!entry.tracked && entry.recording) {
        historyView = entry;
        lastHistory = null;
        readingHistory = false;
        pendingHistory = null;
        if (resultEl) resultEl.hidden = true;
        rememberHistoryLink(videoId);
        renderRangeButtons();
        historyWrap.hidden = false;
        stopHistoryPolling();
        pollHistory();
        historyWrap.scrollIntoView({ behavior: "smooth", block: "start" });
        return null;
      }

      /* A recording of a stream that is still going, which nothing here is
       * recording, is the stream you want to be tracking. Ranking it re-points
       * the chat watcher and the sampler at it, and the timeline carries
       * straight on from what is already stored. */
      if (!entry.tracked && maybeStillLive(entry)) {
        const url = recordingUrl(entry);
        let live = null;
        try {
          live = await watchingNow(entry.video_id);
        } catch {
          live = null;
        }
        if (live && live.is_live && url) {
          await rankThisStream(entry);
          return null;
        }
      }

      /* The stream being tracked is not a past recording — reading it is just
       * the normal live view. */
      historyView = entry.tracked ? null : entry;
      lastHistory = null;
      readingHistory = false;
      pendingHistory = null;
      /* Stay on the Recordings tab: the list is the context for what is being
       * read, and bouncing back to the ranking form loses that. */
      if (historyView) {
        if (resultEl) resultEl.hidden = true;
        rememberHistoryLink(videoId);
      } else {
        setMode("rank");
      }
      renderRangeButtons();
      historyWrap.hidden = false;
      stopHistoryPolling();
      pollHistory();
      historyWrap.scrollIntoView({ behavior: "smooth", block: "start" });
    }

    function showTrackedHistory() {
      const wasReading = !!historyView;
      historyView = null;
      if (wasReading) {
        lastHistory = null;
        rememberHistoryLink(null);
      }
      if (resultEl) resultEl.hidden = !lastPayload;
      if (historyWrap) historyWrap.hidden = !lastPayload;
      stopHistoryPolling();
      if (lastPayload) startHistoryPolling();
    }

    /* Survives a refresh, but is not remembered beyond the session: a sticky
     * past-stream view is exactly the "looks live but isn't" confusion that
     * resuming was written to avoid. */
    function rememberHistoryLink(videoId) {
      try {
        const url = new URL(location.href);
        if (videoId) url.searchParams.set("history", videoId);
        else url.searchParams.delete("history");
        history.replaceState(null, "", url);
      } catch {
        /* a bookmarklet on a page that forbids it — the view still works */
      }
    }

    function renderExportLinks(series) {
      const wrap = $("historyExport");
      if (!wrap) return;
      const id = historyVideoId();
      if (!isFull() || !id || !series || !(series.points || []).length) {
        wrap.hidden = true;
        return;
      }
      wrap.hidden = false;
      const base = localApiBase();
      const csv = $("exportCsv");
      const json = $("exportJson");
      const view = $("exportView");
      if (csv) csv.href = historyExportUrl(base, id, "csv");
      if (json) json.href = historyExportUrl(base, id, "json");
      if (view) {
        view.href = historyExportUrl(base, id, "csv", { minutes: historyMinutes || 0 });
        view.hidden = !historyMinutes;
      }
    }

    function renderRangeButtons() {
      const host = $("historyRange");
      if (!host) return;
      host.innerHTML = HISTORY_RANGES.map(
        (r) =>
          `<button type="button" class="tab-btn${r.minutes === historyMinutes ? " active" : ""}" data-minutes="${r.minutes}">${r.label}</button>`
      ).join("");
      host.querySelectorAll("[data-minutes]").forEach((btn) => {
        btn.addEventListener("click", () => {
          historyMinutes = Number(btn.getAttribute("data-minutes")) || 0;
          readingHistory = false;
          pendingHistory = null;
          renderRangeButtons();
          pollHistory();
        });
      });
    }

    function renderHistory(series) {
      if (!historyWrap) return;
      /* Never redraw the chart out from under a cursor that is reading it: the
       * poll lands every 30s, and replacing the markup would take the tooltip
       * with it mid-hover. Hold the new data until the pointer leaves. */
      if (readingHistory && series && historyWrap.querySelector(".hchart")) {
        pendingHistory = series;
        return;
      }
      const note = $("historyNote");
      const chart = $("historyChart");
      if (!series) {
        historyWrap.hidden = !lastPayload && !historyView;
        if (!historyWrap.hidden) {
          chart.innerHTML = "";
          note.textContent = isFull()
            ? "Waiting for the local server to start sampling this stream…"
            : "A timeline is a Full feature — it needs the local app sampling in the background.";
        }
        return;
      }
      historyWrap.hidden = false;
      lastHistory = series;
      const points = series.points || [];
      if (points.length < 2) {
        chart.innerHTML = "";
        note.textContent = `Collecting — the timeline fills in every ${Math.round((series.sample_seconds || 30))}s.`;
        return;
      }
      const startedAt = historyStart(series);
      renderMetricPicker(points);
      chart.innerHTML = historySvg(
        points,
        startedAt,
        enabledMetrics(),
        categoryLabels(),
        historyScales(),
        currentPrimarySlug()
      );
      wireHistoryHover(chart, points, startedAt);
      const beingRecorded = !!(historyView && historyView.recording);
      const live = (followingTracked() || beingRecorded) && seriesIsFresh(series);
      const title = $("historyTitle");
      if (title) {
        title.textContent = !historyView
          ? "Over this stream"
          : beingRecorded
            ? `Recording now · ${recordingLabel(historyView)}`
            : `Past recording · ${recordingLabel(historyView)}`;
      }
      renderExportLinks(series);
      const rankBtn = $("historyRank");
      if (rankBtn) {
        /* Only worth offering for a stream that is still going: ranking asks
         * Rumble where it sits among what is live now. */
        const canRank =
          isFull() &&
          historyView &&
          recordingUrl(historyView) &&
          (beingRecorded || seriesIsFresh(series) || maybeStillLive(historyView));
        rankBtn.hidden = !canRank;
        rankBtn.textContent = beingRecorded ? "Rank it now" : "Rank it";
      }
      note.textContent = historyCaption(series, {
        categoryLabels: categoryLabels(),
        live,
      });
    }

    /* Follow the cursor along the timeline: nearest sample wins, the guide and
     * markers snap to it, and the card reads out every number that sample
     * actually carries. Native <title> tooltips were not enough — they only
     * appear on an exact hit, after a delay, and cannot show the rank and the
     * viewers together. */
    function wireHistoryHover(chart, points, startedAt) {
      const svg = chart.querySelector(".hchart");
      const tip = chart.querySelector(".htip");
      if (!svg || !tip || points.length < 2) return;
      const model = historyModel(
        points,
        enabledMetrics(),
        categoryLabels(),
        historyScales(),
        currentPrimarySlug()
      );
      const guide = svg.querySelector(".hguide");
      const marks = [...svg.querySelectorAll(".hmark")];

      /* SVG elements have no `hidden` IDL property — assigning one sets a
       * useless expando and leaves the attribute (and so `display: none`) in
       * place. The attribute has to be moved by hand. */
      const reveal = (el, on) =>
        on ? el.removeAttribute("hidden") : el.setAttribute("hidden", "");

      function hide() {
        readingHistory = false;
        if (pendingHistory) {
          const held = pendingHistory;
          pendingHistory = null;
          renderHistory(held);
          return;
        }
        tip.hidden = true;
        reveal(guide, false);
        marks.forEach((mark) => reveal(mark, false));
      }

      function show(event) {
        readingHistory = true;
        const box = svg.getBoundingClientRect();
        if (!box.width) return;
        /* Client pixels -> viewBox units. The SVG scales to its container, so
         * the ratio is whatever the browser settled on this frame. */
        const vx = ((event.clientX - box.left) / box.width) * model.W;
        const t = model.timeAt(Math.max(model.pad.l, Math.min(model.W - model.pad.r, vx)));
        const i = nearestIndex(points, t);
        if (i < 0) return;
        const point = points[i];
        const px = model.x(point.t);

        guide.setAttribute("x1", px);
        guide.setAttribute("x2", px);
        reveal(guide, true);

        /* Each series is sampled at its own rate, so every marker lands on
         * that series' nearest reading rather than on one shared sample. */
        marks.forEach((mark, i) => {
          const line = model.lines[i];
          if (!line || !line.pts.length) return reveal(mark, false);
          const at = nearestIndex(line.pts, point.t);
          if (at < 0) return reveal(mark, false);
          mark.setAttribute("cx", model.x(line.pts[at].t));
          mark.setAttribute("cy", line.y(line.pts[at].value));
          reveal(mark, true);
        });

        tip.innerHTML = historyTipHtml(point, model, startedAt);
        tip.hidden = false;
        /* Sit beside the guide, and flip to its left rather than lie on top of
         * the line once there is no room to the right. */
        const wide = tip.offsetWidth || 150;
        const left = (px / model.W) * box.width;
        const flip = left + 12 + wide > box.width;
        tip.style.left = `${Math.max(4, Math.min(box.width - wide - 4, flip ? left - wide - 12 : left + 12))}px`;
      }

      svg.addEventListener("pointermove", show);
      svg.addEventListener("pointerdown", show);
      svg.addEventListener("pointerleave", hide);
    }

    /* One row per drawn metric — the card and the chart must agree about what
     * is being shown. Metrics are sampled at different rates, so a row falls
     * back to that series' nearest reading and says when it was taken rather
     * than going blank on a sample that did not carry it. */
    function historyTipHtml(point, model, startedAt) {
      const rows = [];
      for (const line of model.lines) {
        if (!line.pts.length) continue;
        const here = metricValue(point, line.meta.key, model.context);
        if (here != null) {
          /* The game line is one line across many games, so say which. */
          const named =
            line.meta.key === "cr:sub" ? model.context.subLabel(point) : null;
          const of = line.meta.key === "r" && point.n ? ` of ${fmt(point.n)}` : "";
          rows.push([
            line.meta.label,
            `${formatMetric(line.meta, here)}${of}${named ? ` (${named})` : ""}`,
          ]);
          continue;
        }
        const i = nearestIndex(line.pts, point.t);
        if (i < 0) continue;
        const near = line.pts[i];
        rows.push([
          line.meta.label,
          `${formatMetric(line.meta, near.value)}${near.note ? ` (${near.note})` : ""} (${clockAt(near.t)})`,
        ]);
      }
      /* Which switch the cursor is sitting after, when there was one. */
      const switched = model.switches || [];
      let current = null;
      for (const event of switched) {
        if (event.t <= point.t) current = event;
      }
      if (current && current.added.length) {
        rows.push(["In category", `${current.added.join(", ")} (since ${clockAt(current.t)})`]);
      }
      const into = startedAt ? elapsedLabel(point.t - startedAt) : "";
      return (
        `<p class="htip-time">${clockAt(point.t, true)}${into ? `<span>${into} in</span>` : ""}</p>` +
        rows
          .map(
            ([label, value]) =>
              `<p><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong></p>`
          )
          .join("")
      );
    }

    function renderResult(data, keepBoard) {
      lastPayload = data;
      resultEl.hidden = false;
      if (refetch) refetch.disabled = false;
      if (!keepBoard) boardKey = "global";
      const stream = data.stream;
      const live = data.watching && data.watching.is_live;
      const kicker = $("kicker");
      kicker.textContent = live
        ? "LIVE"
        : ((data.watching && data.watching.status_label) || "STREAM").toUpperCase();
      kicker.classList.toggle("off", !live);
      $("title").textContent = stream.title || stream.slug;
      $("byline").textContent = stream.channel_name || stream.url;
      $("cats").innerHTML = (data.category_ranks || [])
        .map(
          (c) =>
            `<a href="${c.url}" target="_blank" rel="noopener">${escapeHtml(c.label)}</a>`
        )
        .join(" · ") ||
        [stream.primary_category, stream.secondary_category].filter(Boolean).join(" · ");
      const heroThumb = $("thumb");
      const listed =
        data.catalog &&
        data.catalog.find(
          (c) =>
            (stream.video_id && c.video_id === stream.video_id) ||
            (stream.slug && c.slug === stream.slug)
        );
      const thumbUrl = stream.thumbnail || (listed && listed.thumbnail) || "";
      if (thumbUrl) {
        heroThumb.hidden = false;
        heroThumb.referrerPolicy = "no-referrer";
        heroThumb.src = thumbUrl;
      } else {
        heroThumb.removeAttribute("src");
        heroThumb.hidden = true;
      }
      heroThumb.alt = stream.title || "";
      renderScores(data);
      renderEstimateNote(data);
      renderMeta(data.catalog_size, data.fetched_at);
      renderStats(data);
      renderCharts(data);
      renderTabs(data);
      renderBoard(data);
    }

    /* Pick the last ranked stream back up on a page refresh.
     *
     * Full only: the snapshot lives in the local server, and Lite has none to
     * ask. The rank is restored exactly as it was measured rather than
     * recomputed — a fresh rank means walking the whole live catalog, which is
     * not something a page load should start on its own — so the notice says
     * when it was taken. Viewers come from the liveness check we are making
     * anyway, so the headline number is current even though the rank is not.
     *
     * A stream that has since ended is not resumed: its rank is a historical
     * curiosity, and silently restoring it would look like it was still live. */
    async function resumeLast() {
      if (!isFull() || lastPayload || ranking) return null;
      let payload = null;
      try {
        const res = await fetch(`${localApiBase()}/api/latest`);
        if (!res.ok) return null;
        payload = await res.json();
      } catch {
        return null;
      }
      const stream = payload && payload.stream;
      if (!stream || !stream.video_id) return null;

      let live = null;
      try {
        live = await watchingNow(stream.video_id);
      } catch {
        return null;
      }
      if (!live || !live.is_live) return null;

      payload.watching = live;
      payload.viewers = live.num_watching_now;
      if (urlInput && !urlInput.value.trim()) urlInput.value = stream.url || "";
      rawPayload = payload;
      renderResult(viewOf(payload), false);
      renderRangeButtons();
      startChatPolling();
      startHistoryPolling();
      if (refetch) refetch.disabled = false;
      const when = payload.fetched_at ? clockAt(payload.fetched_at, true) : "earlier";
      showStatus(
        `Picked up where you left off — ${stream.title || stream.slug}. Viewers are live; the rank was measured at ${when}, so Refetch for a fresh one.`,
        "note"
      );
      scheduleAuto();
      return payload;
    }

    async function runRank(url, mode) {
      mode = mode || "full";
      const quick = mode === "quick";
      if (ranking) return;
      ranking = true;
      showStatus("");
      go.disabled = true;
      if (refetch) refetch.disabled = true;
      go.textContent = quick ? "Rank it" : "Ranking…";
      if (refetch) refetch.textContent = quick ? "Refetching…" : "Refetch";
      if (!quick) renderMeta(null);
      setProgress({
        phase: "start",
        label: quick ? "Refreshing viewers…" : "Starting…",
        percent: 4,
      });
      try {
        if (!canReadCatalog()) {
          throw new Error(
            "This page cannot read rumble.com/browse/live (no CORS). Load the folder as an unpacked extension, or click the bookmarklet on a Rumble tab."
          );
        }
        const samePage =
          onRumble() && slugFromUrl(location.href) && slugFromUrl(location.href) === slugFromUrl(url);
        const sameStream =
          lastPayload &&
          lastPayload.stream &&
          slugFromUrl(lastPayload.stream.url) === slugFromUrl(url);
        const data = await rankUrl(url, {
          pageHtml: samePage && !quick ? document.documentElement.outerHTML : null,
          quick: quick && sameStream,
          details: quick && sameStream ? lastPayload.stream : null,
          onProgress: setProgress,
        });
        /* Re-ranking the stream already on screen — a Refetch, an auto-refresh,
         * or the same URL submitted again — keeps whichever board the user was
         * reading. Only a different stream sends them back to Global. */
        if (!sameStream) showAll = false;
        rawPayload = data;
        renderResult(viewOf(data), sameStream);
        /* The API always gets the unfiltered scan — the toggle is a way of
         * looking at this rank, not a different rank to publish. */
        publishSnapshot(data);
        startChatPolling();
        renderRangeButtons();
        startHistoryPolling();
      } catch (err) {
        if (!quick) resultEl.hidden = true;
        showStatus(err.message || String(err));
      } finally {
        ranking = false;
        setProgress({ phase: "done" });
        go.disabled = false;
        go.textContent = "Rank it";
        if (refetch) {
          refetch.disabled = !urlInput.value.trim();
          refetch.textContent = "Refetch";
        }
        scheduleAuto();
      }
    }

    form.addEventListener("submit", (event) => {
      event.preventDefault();
      runRank(urlInput.value.trim(), "full");
    });
    if (refetch) {
      refetch.addEventListener("click", () => {
        const url = urlInput.value.trim() || (lastPayload && lastPayload.stream && lastPayload.stream.url);
        if (url) runRank(url, "quick");
      });
    }
    toggleAll.addEventListener("click", () => {
      showAll = !showAll;
      if (lastPayload) renderBoard(lastPayload);
    });
    if (autoBox) {
      autoBox.checked = storageGet("rr-auto", "") === "1";
      if (autoEvery) {
        const saved = storageGet("rr-auto-ms", "300000");
        if ([...autoEvery.options].some((o) => o.value === saved)) autoEvery.value = saved;
      }
      autoBox.addEventListener("change", () => {
        storageSet("rr-auto", autoBox.checked ? "1" : "0");
        if (autoBox.checked) scheduleAuto();
        else {
          stopAuto();
          if (lastPayload) renderMeta(lastPayload.catalog_size, lastPayload.fetched_at);
        }
      });
    }
    if (autoEvery) {
      autoEvery.addEventListener("change", () => {
        storageSet("rr-auto-ms", autoEvery.value);
        if (autoBox && autoBox.checked) scheduleAuto();
      });
    }
    const rankButton = $("historyRank");
    if (rankButton) {
      rankButton.addEventListener("click", () => {
        if (historyView) rankThisStream(historyView);
      });
    }
    const recordingSearch = $("recordingSearch");
    if (recordingSearch) {
      recordingSearch.addEventListener("input", () => {
        recordingQuery = recordingSearch.value || "";
        /* A narrowed list has different pages; staying on page three of the
         * old one would show nothing. */
        recordingPage = 1;
        renderRecordings();
      });
    }
    const recordingFilters = $("recordingFilters");
    if (recordingFilters) {
      recordingFilters.addEventListener("click", (event) => {
        const btn = event.target.closest("[data-filter]");
        if (!btn) return;
        recordingFilter = btn.getAttribute("data-filter");
        recordingPage = 1;
        recordingFilters.querySelectorAll("[data-filter]").forEach((other) => {
          other.classList.toggle("active", other === btn);
        });
        renderRecordings();
      });
    }
    const recordingChannelPick = $("recordingChannel");
    if (recordingChannelPick) {
      recordingChannelPick.addEventListener("change", () => {
        recordingChannel = recordingChannelPick.value;
        recordingPage = 1;
        renderRecordings();
      });
    }
    const recordingSortPick = $("recordingSort");
    if (recordingSortPick) {
      recordingSortPick.addEventListener("change", () => {
        recordingSort = recordingSortPick.value;
        recordingPage = 1;
        renderRecordings();
      });
    }
    const recordingPager = $("recordingPager");
    if (recordingPager) {
      recordingPager.addEventListener("click", (event) => {
        const btn = event.target.closest("[data-page]");
        if (!btn) return;
        recordingPage += btn.getAttribute("data-page") === "next" ? 1 : -1;
        renderRecordings();
        /* Page two starts at the top of the list, not wherever page one ended. */
        recordingsWrap.scrollIntoView({ block: "nearest", behavior: "smooth" });
      });
    }
    const channelForm = $("channelForm");
    if (channelForm) {
      channelForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        const field = $("channelUrl");
        const url = (field.value || "").trim();
        if (!url) return;
        if (await watchChannel(url)) field.value = "";
      });
    }
    if (modeTabs && isFull()) {
      modeTabs.hidden = false;
      modeTabs.querySelectorAll("[data-mode]").forEach((btn) => {
        btn.addEventListener("click", () => setMode(btn.getAttribute("data-mode")));
      });
    }
    if (noPicksBox) {
      noPicksBox.checked = storageGet("rr-no-picks", "") === "1";
      noPicksBox.addEventListener("change", () => {
        storageSet("rr-no-picks", noPicksBox.checked ? "1" : "0");
        /* Everything needed is already in rawPayload — recompute, never refetch. */
        if (rawPayload) renderResult(viewOf(rawPayload), true);
      });
    }
    if (publishBox) {
      publishBox.checked = storageGet("rr-publish", "1") !== "0";
      publishBox.addEventListener("change", () => {
        storageSet("rr-publish", publishBox.checked ? "1" : "0");
        if (publishBox.checked) pingApi();
        else if (apiLabel) apiLabel.textContent = "paused";
      });
    }
    pingApi();

    const closeBtn = root.querySelector('[data-rr="close"]');
    if (closeBtn) {
      closeBtn.addEventListener("click", () => {
        stopAuto();
        if (opts.onClose) opts.onClose();
      });
    }

    if (install) {
      if (canReadCatalog()) {
        install.hidden = true;
      } else {
        install.hidden = false;
        install.innerHTML = `
          <p><strong>This tab cannot read the live catalog.</strong> Rumble does not send CORS headers on <code>/browse/live</code>.</p>
          <p>Drag <a data-rr="bookmark" href="#">Rank on Rumble</a> to your bookmarks bar, open a livestream, then click it — or load this folder as an unpacked extension.</p>`;
      }
    }

    if (canReadCatalog()) renderMeta(null);
    wireBookmarklet(root);
    return { urlInput, runRank, resumeLast, setMode, openRecording, loadRecordings, root, install };
  }

  async function wireBookmarklet(root) {
    const links = [...root.querySelectorAll("[data-rr=bookmark]")];
    if (!links.length) return;
    try {
      const jsUrl = SCRIPT_URL || new URL("app.js", location.href).href;
      const cssUrl = jsUrl.replace(/app\.js(?:\?.*)?$/, "app.css");
      const [src, css] = await Promise.all([
        fetch(jsUrl).then((r) => r.text()),
        fetch(cssUrl).then((r) => r.text()),
      ]);
      const payload =
        "(function(){if(!/(^|\\.)rumble\\.com$/i.test(location.hostname)){alert('Open a Rumble livestream, then click Rank on Rumble.');return;}" +
        "window.RUMBLE_RANK_CSS=" +
        JSON.stringify(css) +
        ";" +
        src +
        "\nRumbleRank.mountOverlay();})();";
      const href = "javascript:" + encodeURIComponent(payload);
      for (const link of links) {
        link.setAttribute("href", href);
        link.addEventListener("click", (event) => {
          if (link.protocol === "javascript:") event.preventDefault();
        });
      }
    } catch {
      for (const link of links) {
        link.textContent = "Rank on Rumble (open via the extension first)";
        link.removeAttribute("href");
      }
    }
  }

  function mountLanding() {
    const mount = document.getElementById("rr-app") || document.body;
    mount.innerHTML = uiTemplate(false);
    const ui = bindUI(mount, {});
    const params = new URLSearchParams(location.search);
    if (params.get("url")) {
      ui.urlInput.value = params.get("url");
      ui.runRank(params.get("url"));
    } else if (params.get("history")) {
      /* A link straight to a recording, so a refresh keeps you where you were. */
      ui.loadRecordings().then(() => ui.openRecording(params.get("history")));
    } else if (params.get("tab")) {
      /* The tray menu opens tabs directly, so it links to one by name. */
      ui.setMode(params.get("tab"));
    } else if (params.get("resume") !== "0") {
      /* ?resume=0 for anyone who wants a blank page back. */
      ui.resumeLast();
    }
    return ui;
  }

  function mountOverlay() {
    const existing = document.getElementById("rr-host");
    if (existing) {
      existing.remove();
      return existing;
    }
    const host = document.createElement("div");
    host.id = "rr-host";
    host.setAttribute("data-rumble-rank", "1");
    const shadow = host.attachShadow({ mode: "open" });
    const style = document.createElement("style");
    style.textContent = global.RUMBLE_RANK_CSS || "";
    const wrap = document.createElement("div");
    wrap.innerHTML = uiTemplate(true);
    shadow.appendChild(style);
    shadow.appendChild(wrap);
    document.documentElement.appendChild(host);
    const ui = bindUI(wrap, { onClose: () => host.remove() });
    const current = location.href.split("?")[0];
    if (slugFromUrl(current) || EMBED_RE.test(current)) {
      ui.urlInput.value = current;
      ui.runRank(current);
    }
    return host;
  }

  function boot(opts) {
    opts = opts || {};
    cachePurge(false);
    if (opts.overlay || (onRumble() && !document.getElementById("rr-app"))) {
      return mountOverlay();
    }
    return mountLanding();
  }

  global.RumbleRank = {
    boot,
    mountLanding,
    mountOverlay,
    rankUrl,
    listLivestreams,
    listCategoryLivestreams,
    parseLiveCards,
    parseCategoryGrid,
    parseHumanNumber,
    slugFromUrl,
    parseStreamPage,
    pickThumbnail,
    categorySlugFromHref,
    viewerHistogram,
    audienceShare,
    canReadCatalog,
    clearCache,
    edition,
    historySvg,
    historyModel,
    availableMetrics,
    categoryContext,
    maybeStillLive,
    recordingUrl,
    climateCaption,
    climateBarsHtml,
    CLIMATE_METRICS,
    historyCaption,
    historyExportUrl,
    primarySlugFromPoints,
    recordingLabel,
    filterRecordings,
    sortRecordings,
    recordingChannels,
    recordingChannelKey,
    RECORDING_SORTS,
    pageOf,
    recordingHaystack,
    RECORDING_FILTERS,
    seriesIsLive,
    seriesIsFresh,
    clockAt,
    categorySwitches,
    wentLiveAt,
    logTicks,
    logBound,
    nearestIndex,
    axisTicks,
    elapsedLabel,
    withoutEditorPicks,
    onRumble,
    asExtension,
  };

  if (typeof document !== "undefined") {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", () => {
        if (document.getElementById("rr-app")) boot();
      });
    } else if (document.getElementById("rr-app")) {
      boot();
    } else if (onRumble()) {
      boot({ overlay: true });
    }
  }
})(typeof window !== "undefined" ? window : globalThis);
