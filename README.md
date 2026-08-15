# Rumble Rank

Paste a Rumble livestream URL and rank it among streams that are live right now.

## Windows (easiest)

1. Install [Python](https://www.python.org/downloads/) once. Check **Add python.exe to PATH**.
2. Double-click **`Start Rumble Rank.bat`**.
3. A browser tab opens at http://127.0.0.1:8765 — paste a stream URL and rank.

No Chrome developer mode, no unpacked extension. The local app fetches Rumble for you and also serves the JSON API.

Leave the black window open while you use it. Close that window to stop.

Rumble’s official [Live Stream API](https://rumble.support/help/how-to-use-rumble-s-live-stream-api) is keyed to *your* stream and cannot list anyone else’s.

## Why a normal webpage is not enough

| Surface | CORS from a random website |
| --- | --- |
| `GET /browse/live?page=N` (the catalog) | **No** |
| Stream page HTML | **No** |
| `GET wn0.rumble.com/service.php?name=video.watching-now&video_id=` | Yes |
| `GET /embedJS/u3/?request=video&ver=2&v=` | Yes |

A tab opened as a file or random website cannot read `/browse/live` (no CORS). Ways around that:

1. **Windows double-click** (`Start Rumble Rank.bat`) — local app proxies Rumble. Best for most people.
2. **Unpacked extension** — `host_permissions` let the page fetch Rumble.
3. **Bookmarklet** — runs *on* rumble.com, so `/browse/live` is same-origin.

## Install in Chrome (unpacked extension)

This is not on the Chrome Web Store. You load the folder yourself. That is normal for a local project.

### 1. Get the folder

You need the `rumble_rank` directory that contains `manifest.json`, `app.js`, `app.css`, `index.html`, and `background.js`. Unzip it somewhere permanent (for example `Documents\rumble_rank`). Don’t move or rename that folder after install, or Chrome will disable the extension.

### 2. Open the extensions page

In Chrome’s address bar type:

```
chrome://extensions
```

and press Enter.

Edge: `edge://extensions`  
Brave: `brave://extensions`

### 3. Turn on Developer mode

Top right of that page, switch **Developer mode** on. You should then see **Load unpacked**, **Pack extension**, and **Update**.

### 4. Load this folder

1. Click **Load unpacked**.
2. Select the `rumble_rank` folder itself (the one that **directly** contains `manifest.json`), not its parent.
3. **Rumble Rank** should appear in the list, enabled.

If Chrome says it cannot find a manifest, you selected the wrong folder.

### 5. Pin it and open it

1. Click the puzzle-piece **Extensions** icon to the right of the address bar.
2. Pin **Rumble Rank**.
3. Click the Rumble Rank toolbar icon. A new tab opens with the ranker.
4. Paste a Rumble watch URL (`https://rumble.com/v….html`) or embed URL and click **Rank it**.

The first rank can take a minute while it walks the live catalog.

### After you update the files

On `chrome://extensions`, find Rumble Rank and click the reload arrow. Then close the old ranker tab and open it again from the toolbar icon.

### Warnings you may see

- **“Disable developer mode extensions”** on startup — expected. Choose to keep them. It goes away only if the extension is published to the store.
- Chrome may ask for access to `rumble.com` (and `127.0.0.1` if you use the local API). Allow that, or ranking cannot fetch the live list.

### Optional: local JSON API from the extension

The extension cannot open a port. If you want `http://127.0.0.1:8765/api/summary` for OBS or scripts:

1. Install Python and run `Start Rumble Rank.bat` **or** `python api_server.py`.
2. In the ranker tab, leave **Publish to local API** checked (green = connected).
3. Rank once. Then poll the API as below.

### Firefox

1. Open `about:debugging#/runtime/this-firefox`.
2. **Load Temporary Add-on…**
3. Choose `manifest.json` inside `rumble_rank`.
4. Temporary add-ons are removed when Firefox quits; load it again next time.

## Local read-only JSON API

Chrome extensions **cannot** open a TCP port. If you use the extension instead of the .bat app, start the same companion and leave **Publish to local API** on:

```bash
python3 api_server.py          # http://127.0.0.1:8765
```

| Method | Path | Role |
| --- | --- | --- |
| `GET` | `/api/health` | Is the server up, and is there a snapshot? |
| `GET` | `/api/latest` | Full last payload (including catalogs) |
| `GET` | `/api/summary` | Ranks, shares, likes — no catalog arrays |
| `GET` | `/api/stream` | SSE: one `event: rank` JSON object per ingest |
| `POST` | `/api/ingest` | Ranker only, localhost only |

Example:

```bash
curl -s http://127.0.0.1:8765/api/summary
curl -sN http://127.0.0.1:8765/api/stream
```

## Bookmarklet

Open `index.html` from the extension tab (or any `http` server of this folder). Drag **Rank on Rumble** to the bookmarks bar. Open a livestream on rumble.com and click it.

## What it measures

1. Resolve the URL to a numeric `video_id`, plus primary/secondary category slugs from the stream page.
2. Walk `/browse/live` until there is no `rel=next` for **global** rank.
3. Walk `/category/{slug}` live grids (`rum-videos-grid` JSON, `video_type=live`) for **category** rank. Secondary category is ranked the same way when present.
4. Read exact viewers from the watching-now service.
5. Report **#N of M** globally and in each category, using current `watching_now` order.
6. Plot a **viewer mix** bar chart for each ranking: share of streams at 0, 1, 2, … viewers (then wider buckets), with this stream’s bucket marked.
7. For **categories only**, also rank and chart **likes** (`rumble_votes` on the category live grid). Global `/browse/live` cards do not include likes.
8. Compare viewers to **live Editor Picks** (`/editor-picks`): “better than X of Y live picks.”

If a stream is live but missing from a listing (not on `/browse/live` yet), rank is **estimated**: insert by `watching_now` among listed streams and show `~#N`. Refetch until Rumble lists it.
