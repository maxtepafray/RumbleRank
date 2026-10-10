<div align="center">

<img src="rumble_rank/web/icons/icon-128.png" width="96" alt="">

# Rumble Rank

**Paste a Rumble livestream URL. Find out where it ranks among every stream that is live right now.**

Global rank · category rank · like rank · viewer-mix charts · chat activity · a local JSON API for OBS

**Full** — self-contained app for Linux and Windows, no Python install required
**Lite** — browser extension or bookmarklet, nothing to run

[![License: MIT](https://img.shields.io/badge/License-MIT-c6f04d.svg)](LICENSE)
![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-c6f04d.svg)
![No dependencies](https://img.shields.io/badge/dependencies-none-c6f04d.svg)

</div>

---

## Two editions

Both rank exactly the same way, off the same public pages. They differ in what a
page is *allowed* to do without a server behind it.

| | **Lite** — extension / bookmarklet | **Full** — the app |
| --- | :---: | :---: |
| Global, category and like ranks | ✅ | ✅ |
| Viewer and like mix charts | ✅ | ✅ |
| Editor Picks: crowns, comparison, rank-without | ✅ | ✅ |
| Cached scans across reloads | ✅ | ✅ |
| Reads Rumble directly (no proxy) | ✅ | — |
| Local JSON API + SSE for OBS | with Full running | ✅ |
| **Chat activity** — active chatters, engagement | — | ✅ |
| **Stream timeline** — viewers and rank over time, past recordings, export | — | ✅ |
| **Broadcast reports and comparisons** — summarize and compare saved runs | — | ✅ |
| **Headless recording** — keeps going with the browser shut | — | ✅ |
| **Streaming climate** — how much of Rumble is live, over time | — | ✅ |
| **Watched channels** — record a channel's streams automatically | — | ✅ |
| To install | load unpacked / drag a bookmarklet | download a build |

Chat is the one hard split: Rumble's chat feed answers 403 to any browser
`Origin` that is not rumble.com, so only a server can hold that connection. Lite
says so in place of the chat panel rather than hiding it.

The running app tells you which edition it is — a **Lite** or **Full** badge sits
beside the title and in the footer.

---

## Install Full

### Linux — AppImage

Download the AppImage from [Releases](https://github.com/maxtepafray/RumbleRank/releases), then:

```bash
chmod +x Rumble_Rank-*.AppImage
./Rumble_Rank-*.AppImage
```

Python is bundled. Nothing else to install. Your browser opens at <http://127.0.0.1:8765>.

### Windows

For Windows 10/11 (64-bit), download **`RumbleRank-<version>-win64.zip`**
from [Releases](https://github.com/maxtepafray/RumbleRank/releases), extract the
whole folder, and double-click **`RumbleRank.exe`**. Keep its files together.
Python is included; no administrator access or terminal commands are needed.
Older ZIP releases that lack the EXE use `Rumble Rank.bat` instead.

The app opens in your browser and runs in the system tray. Closing the browser
keeps recordings running. Choose **Quit** from the tray menu to stop it.
Opening the app again reopens the running instance. The included
`Rumble Rank.bat` provides a console for troubleshooting.

Fresh installations store data in `%LOCALAPPDATA%\RumbleRank`; existing data
from older versions stays in its original location. To update a portable copy,
quit it and extract the newer ZIP into a new folder. Recordings and watched
channels live separately from the program files.

**Experimental MSI:** development builds can also provide a `.msi` installer
with Start menu shortcuts and Windows Settings → Apps uninstall support.
Quit Rumble Rank before installing, upgrading, repairing, or uninstalling.
After installation, open **Rumble Rank** from Start; **Stop Rumble Rank** stops
recording. Uninstall preserves user data. The ZIP remains the recommended
option while MSI validation continues. The earlier Setup EXE is on hold after
a Microsoft Defender detection in Windows 11 testing.

<details>
<summary>Using an already-installed Python instead</summary>

If you'd rather not download the bundle and already have
[Python](https://www.python.org/downloads/) (ticked **Add python.exe to PATH**),
double-click **`scripts\Rumble Rank.bat`** from a source checkout.

</details>

### From source — any platform

```bash
git clone https://github.com/maxtepafray/RumbleRank
cd RumbleRank
python3 -m rumble_rank
```

There are no third-party dependencies — the standard library is all it needs.
`pip install .` also works, and puts a `rumble-rank` command on your PATH.

---

## Use it

Paste a Rumble watch URL (`https://rumble.com/v….html`) or an embed URL, click **Rank it**.

The first rank takes up to a minute — it walks the entire live catalog. After that,
catalog scans are cached for 90 seconds and **Refetch** is fast. Refetch and
auto-refresh fetch the stream page again for current likes as well as viewers;
other streams’ counts still come from the cached catalog. The cache is kept in
`localStorage`, so a reload or a second tab reuses the last scan instead of walking
the catalog again; stored scans are discarded after 30 minutes.

### Options

```
rumble-rank [--host HOST] [--port PORT] [--no-browser] [--quiet] [--version]
```

| Flag | Default | What it does |
| --- | --- | --- |
| `--host` | `127.0.0.1` | Interface to bind. Also `RUMBLE_RANK_HOST`. |
| `--port` | `8765` | Port to bind. Also `RUMBLE_RANK_PORT`. |
| `--no-browser` | — | Don't open a tab. Implied when there is no display. |
| `--quiet` | — | Log errors only, not every request. |
| `--daemon` | — | Detach and keep running in the background. |
| `--no-tray` | — | Don't put an icon in the system tray. |

```
rumble-rank [start|stop|restart|status|autostart [--off]]
```

> **Bind to localhost.** `--host 0.0.0.0` exposes the UI to your network. The
> `/proxy` and `/api/ingest` endpoints stay localhost-only regardless, but the
> UI and read endpoints do not — only widen the bind on a network you trust.

---

## What it measures

1. Resolves the URL to a numeric `video_id`, plus primary and secondary category slugs from the stream page.
2. Walks `/browse/live` until there is no `rel=next` — that's the **global** rank.
3. Walks `/category/{slug}` live grids (`rum-videos-grid` JSON, `video_type=live`) for **category** rank. A secondary category is ranked the same way.
4. Reads exact viewer counts from Rumble's watching-now service.
5. Reports **#N of M** globally and per category, ordered by current `watching_now`.
6. Plots a **viewer mix** bar chart per ranking — the share of streams at 0, 1, 2, … viewers, with this stream's bucket highlighted.
7. For categories, also ranks and charts **likes** (`rumble_votes`). The global `/browse/live` cards don't carry likes, so there is no global like rank.
8. Compares viewers against live **Editor Picks** (`/editor-picks`): "better than X of Y live picks."
9. Measures **chat activity** for the tracked stream: distinct people posting in a
   rolling 5-minute window, chat engagement (that window's chatters as a percent
   of viewers), messages per minute, and session totals.
10. Keeps a **timeline** of the tracked stream — viewers and chat sampled every
    30 seconds, rank recorded on every rank — and charts it.

Tick **Rank without Editor Picks** to drop Rumble's promoted streams from the
comparison: every rank, count, percentile, share and chart is recomputed from the
same scan without them, so you see where the stream sits among organic streams.
The stream being ranked is never dropped, even when it is itself a pick, and the
local JSON API keeps publishing the unfiltered ranks.

If a stream is live but not yet listed, the rank is **estimated** — inserted by
`watching_now` among the listed streams and shown as `~#N`. Refetch until Rumble
lists it.

---

## Local JSON API

The app serves a read-only API on the same port — useful for OBS overlays, bots, or scripts.

| Method | Path | Role |
| --- | --- | --- |
| `GET` | `/api/health` | Is the server up, and is there a snapshot? |
| `GET` | `/api/version` | Name, release version, and which commit this build came from. |
| `GET` | `/api/latest` | The full last payload, including catalog arrays. |
| `GET` | `/api/summary` | Ranks, shares, likes, chat activity — no catalog arrays. |
| `GET` | `/api/chat` | Live chat activity for the tracked stream. |
| `GET` | `/api/history` | Viewers, rank and chat over time for one stream. |
| `GET` | `/api/histories` | Every stream with a stored timeline, each summarised. |
| `GET` | `/api/recording` | What is being recorded with no browser open. |
| `GET` | `/api/climate` | How much of Rumble is live, over time. |
| `GET` | `/api/channels` | Channels being watched. |
| `POST` | `/api/channels` | Watch or unwatch a channel. Localhost only. |
| `POST` | `/api/record` | Start recording a stream by URL. Localhost only. |
| `GET` | `/api/history/export` | One timeline as CSV, JSON or JSONL. |
| `GET` | `/api/stream` | SSE: one `event: rank` JSON object per ingest. |
| `POST` | `/api/ingest` | Ranker only, localhost only. |

```bash
curl -s  http://127.0.0.1:8765/api/summary
curl -sN http://127.0.0.1:8765/api/stream
```

`/api/latest` and `/api/summary` return `404` until you have ranked something at
least once. Turn on **Auto-refresh** in the UI to keep the snapshot warm.

### Refreshing the page

Full picks the last ranked stream back up on a page load, so a refresh — or
reopening the tab after a reboot — does not start from a blank box. The stream
has to still be live: one that has ended is left alone rather than shown as
though it were still running. The rank is restored exactly as it was measured
(a fresh one means walking the whole live catalog, which is not something a page
load should start on its own) while the viewer count comes back live, and the
notice says when the rank was taken. Append `?resume=0` for a blank page.

### Which build am I running?

```bash
curl -s http://127.0.0.1:8765/api/version
```

```json
{ "name": "Rumble Rank", "version": "0.9.1", "build": "v0.9.1-3-gabc1234",
  "commit": "abc1234", "built_at": "2026-08-22T21:19:28+00:00", "source": "build" }
```

`version` is the release number; `build` is `git describe`, so a build three
commits past a tag says so (and a dirty tree is marked `-dirty`). The build
scripts stamp it into the package at build time — a packaged AppImage has no
`.git` to ask — and a source checkout describes itself live instead. Artifacts
built off an exact release tag keep a clean name; anything else carries the
describe string, so two dev builds can never be mistaken for each other. The
footer shows the build string whenever the app is serving it.

### Chat activity

While the local app is running and **Publish to local API** is ticked, the server
follows the tracked stream's chat and counts who is actually talking:

```bash
curl -s http://127.0.0.1:8765/api/chat
```

```json
{ "active_chatters": 53, "engagement_percent": 2.98,
  "messages_per_minute": 58.9, "session_chatters": 53, "warming_up": false }
```

Rumble's chat feed is Server-Sent Events at `{chat_api}/chat/{chat_id}/stream`,
both read off the stream page. It needs no key, but it answers **403 to any
browser `Origin` that is not rumble.com** — so the connection is held by the
local server, and this is the one feature the extension cannot do on its own.
One stream is followed at a time: ranking another moves the watcher, which
resets the counters. `warming_up` is true until the 5-minute window is genuinely
covered; the feed replays roughly 50 recent messages on connect, so a busy chat
fills in immediately and a quiet one takes the full five minutes.

### Stream timeline

Full samples the tracked stream in the background and charts where it has been,
not just where it is:

```bash
curl -s "http://127.0.0.1:8765/api/history?minutes=60&points=400"
```

```json
{ "video_id": "443990646", "started_at": 1787422116, "count": 4,
  "sample_seconds": 30, "persisted": true,
  "points": [ {"t": 1787436128, "v": 1780, "r": 1, "n": 1200, "l": 40, "s": 1787422116},
              {"t": 1787436155, "v": 1774, "e": 1.69, "c": 30, "m": 15.2} ] }
```

`started_at` (and `s` on a ranked point) is when the stream went live, so every
point can be read as a wall-clock time *and* as a position in the run. The chart
labels its time axis both ways, and the tooltip says "6:22:30 PM · 2h 15m in".

Time-range buttons show the final 15 minutes, hour, or other selected duration
of a past recording, anchored to its last stored sample. Live recordings use a
rolling window ending now. For past recordings, **Earlier** and **Later** move
by the selected duration. The slider selects any chunk (left is oldest), and
**Latest chunk** returns to the end. Dates and a chunk number identify the
selected interval; the first chunk may be shorter. Each slider position has a
clickable tick labeled with its chunk number, weekday/date, and start time. Long
recordings use a horizontally scrollable tick rail.

**Include only live time** excludes the upcoming period using the confirmed
broadcast start, and excludes time after a confirmed end when available. It
updates chunk counts, the slider, **All**, and **This view as CSV** together.
The preference is remembered; the toggle is unavailable when no confirmed start
is known. Whole-run exports still include every saved sample.

**All** shows the whole stored run (or its live portion with the toggle enabled); **This view as
CSV** uses the same time bounds as the chart.

The timeline sits directly below the stream summary. **Overview**, **Audience**,
**Rankings**, and **Chat** select useful views; **Advanced** offers individual
metrics and scales. Overview shows viewers, global rank, and messages per minute
when available. Each unit gets its own panel, while global and category ranks
share one position panel. All panels share time coordinates and a synchronized
cursor. Their summaries show the latest recorded value, measurement time, change
since the previous reading, and (for counts and rates) the peak in the selected view.

Ranks default to a fitted linear axis, with better positions higher up. Under
Advanced, **Log rank scale** compresses wide rank ranges, **Anchor #1 at top**
keeps the best possible rank visible, and **Counts from zero** controls whether
count/rate axes start at zero or fit the observed range. Existing saved scale
preferences are preserved. Each rank panel labels the active scale.

The subcategory rank follows the stream's current genre or game; individual
category lines remain available in Advanced. Category-switch markers identify
changes. Viewers and chat are measured more frequently than rank: rank readings
use dashed connectors and dots when space permits, and unusually long gaps
(relative to each metric's observed cadence) break the line. This gap detection
is approximate for heavily thinned or very short histories.

Hover or tap to inspect readings across every panel. Keyboard users can focus a
chart and use Left/Right, Home/End, and Escape. Sparse metrics show their last
measurement at or before the cursor, including its time; a future measurement
is never substituted. Charts adapt their drawing width and time-label density
to the available space. When a graph crosses a local calendar-day boundary,
its time axis adds a separate date row (including years across New Year).
Tooltips and measurement timestamps always include the full local date, so
readings from different days cannot be confused.

Viewer distributions default to eight labeled audience bands, with **More
detail** restoring the fine buckets. “You” marks the stream's band. Bar heights
are proportional to actual counts, including zero-height empty bands; hover or
focus a band for counts and percentages. The standing summary counts streams
with strictly fewer viewers (or likes), and reports ties separately.

**Game and category switches** are caught for free: each ranked point records
the categories it was ranked in, so a change between two of them is a switch.
They get a rail of their own above the plot — a marker down the chart for the
moment, the name of the new game up where nothing else is drawn — and are
counted in the caption, listed in the tooltip
("In category: Chrono Trigger, since 07:45 PM"), and served as
`category_switches` on `/api/history`. Only ranked points carry categories, so a
switch is dated no more precisely than the ranks either side of it — rank more
often (auto-refresh) and the timing tightens.

Two cadences, because the two numbers cost very different amounts. Viewers (`v`)
and chat (`c`, `e`, `m`) are cheap, so a sampler takes them every 30 seconds
whether or not a browser is open — leave the app running and the curve keeps
filling in. Rank (`r`, with `n` the catalog size and `cr` the per-category ranks)
costs a full catalog walk, so it is only recorded when you rank. **A point with
no `r` means rank was not measured then, not that the stream fell off the
chart** — the UI draws rank as marked points on their own inverted axis, #1 at
the top.

Points are appended to one JSONL file per stream under the data directory shown
at startup (override with `--history-dir` or `RUMBLE_RANK_HISTORY_DIR`), so a
24/7 stream keeps its curve across restarts. Retention is 7 days or 20,000
points per stream, whichever comes first, and the 60 most recent streams. Pass
`--no-history` to record nothing and write nothing.

Query it with `minutes=` (a rolling window), `since=` and `until=` (epochs),
`points=` (a cap — the series is thinned to fit, always keeping every rank point)
and `video_id=` (defaults to the tracked stream).

### Past recordings

Anything being recorded right now — including headlessly, from a watched
channel — appears in **Recordings** marked `live · recording now`, with its
current audience. Opening one shows the timeline the server is writing and keeps
it updating; it does not re-rank the stream, because the server already knows
where it sits.

Search narrows the list by title, channel, category or video id, and every word
typed has to match — so `gaming rant` finds the one stream both apply to.
**All / Recording / Ended** splits what is still running from what has
finished, **Account** narrows to one channel — counting the same channel as one
however Rumble spelt it that day, tracking parameters and all — and **Sort**
orders by newest, audience, runtime or best rank. A recording that has no rank
yet, or no audience recorded, sorts to the bottom rather than to either end: it
is not rank zero and not the worst rank either. The list pages twelve at a
time.

All of that happens in the page, not the server: retention keeps at most sixty
recordings, they arrive in one `/api/histories` call, and a keystroke that costs
a round trip is a keystroke that feels slow.

**Rank it now** on that timeline gets the whole page for it — hero, score
blocks, leaderboard, viewer and like mix, chat activity — because none of that
is in a recording: the server stores where a stream sits, not the field around
it, and only a catalog walk can produce that. Opening a live stream that
nothing here is recording ranks it the same way, since that is the only way to
learn where it sits at all.

The **Recordings** tab beside the stream URL lists every stream with a stored
timeline — newest first, with when it ran, how long for, its peak viewers, its
best rank and how often it changed category. Pick one and it draws in the same
chart, with the same metrics, ranges and tooltip. This works for streams that
have *ended*, which is the one thing refreshing the page deliberately will not do.

```bash
curl -s http://127.0.0.1:8765/api/histories
```

A recording is named from what was recorded alongside it (`<video_id>.meta.json`,
written on each rank and swept with its timeline). Recordings made before that
existed list as `Video <id>` with their dates until the stream is ranked again.

Nothing on disk says a stream *ended* — only that sampling stopped — so a
recording nobody has added to for a few sample intervals is described in the past
tense: `3.3 h of a 6h 49m run · 06:21 PM → 08:58 PM`. That first figure is what
was recorded; the second is how long the stream had been going, since recording
usually starts well after the stream did.

**A recording of a stream that is still going is not history.** Recordings sampled
in the last hour are checked against Rumble and marked `live` with their current
viewer count; clicking one ranks it and picks tracking back up, so the chat
watcher and the sampler point at it again and the timeline carries on from what
is already stored — rather than opening it read-only as though it had finished.

`?history=<video_id>` opens a recording directly, and selecting one puts it in the
address bar, so a refresh keeps you where you were.

### Longer ranges

The chart's ranges run **15m / 1h / 6h / 12h / 24h / All**. A day at 30-second
sampling is 2,880 points; they are thinned to fit the chart, keeping every ranked
point, so the shape survives even though the samples are not all drawn. "All" is
bounded by retention, not by the chart.

### Broadcast reports and comparisons

Open a recording and expand **Broadcast report** for observed peak viewers,
time-weighted average viewers, best observed rank, net likes gained, and the
busiest saved chat-rate sample. **Download report (JSON)** saves the summary
and stream metadata. Reports use the whole retained recording, even when the
chart is showing a short time chunk; ongoing recordings produce a report so far.

Average viewers uses the earlier sample's value over each covered interval.
Missing viewer samples, waiting/ended periods, and gaps longer than three sample
intervals (at least 90 seconds) do not contribute. Coverage is shown explicitly.
Likes gained requires at least two saved like counts and can be negative. Peaks
and ranks describe observed samples, so late starts, collection gaps, and
retention limits can omit part of a broadcast.

In **Recordings → Compare broadcasts**, choose two recordings and compare
viewers, likes, or chat messages per minute. Each line starts at elapsed time
from its saved live-start timestamp; when that is unknown, it uses the first
saved sample and labels the fallback. A recording that began late stays offset
from zero. Gaps remain visible. Hover over the chart or use the elapsed-time
slider (including keyboard controls) to inspect nearby samples. The table
compares whole-recording reports. Click **Compare** again to refresh an ongoing
recording's snapshot.

The `/api/history` response includes a `report` object calculated before chart
filtering/thinning. Comparisons request unthinned retained samples with
`points=0`; they do not trigger a new Rumble catalog scan.

### Exporting

**Export ▾** on the chart offers the whole run as CSV or JSON, and the range you
are looking at as CSV:

```bash
curl -s "http://127.0.0.1:8765/api/history/export?video_id=443991722&format=csv" -o run.csv
```

`format=` is `csv`, `json` (what `/api/history` serves) or `jsonl` (the stored
lines verbatim). Exports are not thinned unless you ask with `points=`. The CSV
carries `t,iso,elapsed_seconds`, then the metrics, then one `rank:<slug>` column
per category the stream was in — a sparse column per game rather than a guess at
which category was the "real" one.

### Headless recording

Recording does not need a browser. Rank used to: walking the live catalog was
something only the page could do, so a timeline recorded overnight had a viewer
line and a rank that stopped when the tab closed. Full now walks the catalog
itself, so a stretch recorded with nothing open looks the same as a watched one.

```bash
python3 -m rumble_rank --record https://rumble.com/v7ein4w-…html
curl -s http://127.0.0.1:8765/api/recording
```

- **It stops when the stream does.** Every cycle asks whether the stream is still
  live and retires the recording when it is not, instead of asking about a dead
  stream every thirty seconds forever. A stream that simply stops answering is
  given half an hour before being given up on — silence is not the same as over.
- **It resumes on startup.** A reboot or an update picks the newest recording
  back up if that stream is still live, so a 24/7 channel keeps one timeline.
- **"Live stream not found" is an answer.** Rumble retires an ended stream by
  refusing the watching-now call with a 409, and the recorder has to tell that
  apart from the network being down — one means stop, the other means wait.
  Silence is given half an hour before a recording is let go, and each
  recording is timed on its own: with one clock between them, a single live
  stream keeps every dead one alive.
- **A rank is only recorded against a complete walk.** A page that fails is
  retried, and if the walk still ends early the point keeps its viewers and
  chat but carries no rank — a stream measured against a fifth of the field
  reads as five times better than it is, and nothing about the number would
  look wrong.
- **Three jobs, three clocks.** Asking a watched channel what it has on is one
  small request, so it happens often (`--channel-every`, two minutes). A rank
  costs a catalog walk, so it is slower (`--rank-every`, five minutes). A reading
  of the whole site is the same walk and the field moves slowly, so it is rarer
  still (`--climate-every`, thirty minutes). `--no-headless` turns the lot off
  and leaves ranking to the browser.

The parsing this needs now exists twice: in `web/app.js` for the page and in
`rumble_rank/catalog.py` for the server. That is the price of recording with
nothing open, and `scripts/test_catalog.py` runs both over the same saved pages
so they cannot quietly disagree.

### Streaming climate

Every recording cycle walks the whole live catalog to place one stream in it.
That walk describes the entire field, so each one also writes down what Rumble
looked like at that moment — and the **Streaming climate** tab charts it:

```bash
curl -s "http://127.0.0.1:8765/api/climate?minutes=1440"
```

The climate charts use the same separate panels and synchronized cursor as the
stream timeline, so streams and viewers have distinct rulers. Select additional
metrics to inspect audience distribution statistics over time.

How many streams are live, how many people are watching, how many streams have
any audience at all, and the shape of the field — median, 90th percentile,
biggest, mean, and the spread across audience sizes. It is a lopsided picture and
worth seeing plainly: in a typical reading, ~800 streams are live, ~40% of them
have nobody watching, the median stream has one viewer, and the biggest has
thousands.

A reading is arithmetic over a walk, so when something is being recorded it is
nearly free — but the walk itself is dozens of page fetches, so readings are
taken rarely (`--climate-every`, thirty minutes by default). The field moves
slowly enough that this loses nothing.

### Watched channels

The **Watched channels** tab keeps a list of channels; when one goes live its
stream starts recording itself, with no browser and nothing to press.

```bash
python3 -m rumble_rank --watch https://rumble.com/c/SomeChannel
curl -s http://127.0.0.1:8765/api/channels
```

Watching is done by the recorder, so `--no-headless` turns it off: the list is
still there and still editable, and the tab says plainly that nothing is
watching it rather than leaving a channel sitting at "not seen live yet"
through an entire stream.

The list lives in `channels.json` beside your recordings, so it survives
restarts — and it belongs to that data directory, so pointing `--history-dir`
somewhere else gives you a different list, not a lost one. It is re-read before
every change, so a second instance sharing the directory, or an edit made by
hand, is merged rather than overwritten.

Each channel is asked directly — one small request to its live tab — rather than
waiting for a stream to turn up in a catalog walk. That is cheaper than walking
the catalog, and it sees something the catalog cannot: **a stream that has not
started yet.**

Recording is separate from broadcasting: an upcoming stream is labeled
**upcoming**, even while its waiting audience is being recorded. Viewer/chat
samples preserve the observed status; missing status in older recordings is
unknown, not evidence that the broadcast started. The timeline's start marker
requires a confirmed live observation (or an actual start timestamp in legacy
samples). Channel discovery likewise keeps upcoming sightings separate from
last-live times.

A scheduled stream appears on its channel before it goes live, so recording can
begin during the pre-stream: how many people are waiting, how that builds, and
the moment the wait ends. The timeline marks that moment, and the caption says
how long the pre-stream ran and how many were there at its peak. `POST
/api/record` and `--record` will take a stream that has not started, too.

Several streams record at once, and each gets the full set: viewers every 30
seconds, its own chat connection, engagement, message rate, and a rank each
cycle. Chat connections are capped (five), since each is a live stream held
open; the one you are ranking is never the one dropped.

### Which browser it says it is

The requests Full makes on your behalf should look like the browser you use, not
like a user agent frozen at whatever Chrome was current when this was written.
The first time you load the UI, the server keeps that browser's `User-Agent` and
`Accept-Language` (in `agent.json`, beside your recordings) and uses them for
everything it fetches from Rumble afterwards, including with nothing open.

Only real page loads count — the API is full of `curl`, and a shell session
should not have the server introducing itself to Rumble as curl.

### Run it as a background service

```bash
rumble-rank --daemon        # detach and keep recording
rumble-rank status          # running? which pid? starting at login?
rumble-rank stop            # ask it to stop, and wait until it has
rumble-rank autostart       # start at login (--off to undo)
```

The same four commands work on Linux and Windows; almost nothing behind them is
shared, because Windows has no `fork`, no `/proc`, and no `SIGTERM`.

| | Linux | Windows |
| --- | --- | --- |
| Detach | double fork, `setsid` | re-run detached, `DETACHED_PROCESS` |
| State | `$XDG_RUNTIME_DIR`, `~/.local/state` | `%LOCALAPPDATA%\RumbleRank` |
| Stop | `SIGTERM` | a named event the instance waits on |
| Login entry | XDG `.desktop` file | `HKCU\…\Run` registry value |
| Tray | D-Bus StatusNotifierItem (KDE, XFCE, GNOME + AppIndicator) | `Shell_NotifyIcon` on a hidden window |

`--daemon` double-forks on Linux, so the server outlives the terminal that
started it and can never pick up a controlling terminal again. Windows cannot
fork, so it re-runs itself detached instead and the copy writes its own pid
file — only that copy knows its own start time, which is what makes the file
readable later rather than merely present.

Two details worth knowing, because both were bugs first:

- The port is checked, and the fork happens, **before** the recorder exists. A
  forked child keeps only the thread that called fork, so daemonising after the
  recorder had started would leave a background server with no recorder in it —
  running, serving, silently recording nothing.
- `stop` never signals a pid it cannot prove is ours. A pid file outlives the
  process that wrote it, and that number is eventually reused, so the file
  records the process's *start time* beside its pid: a recycled pid has a
  different one. On Linux that is checked alongside the command line, so a pid
  file naming `init` stops nothing even if the times somehow agreed. Windows
  has no command line to read, so the proof there is the named stop event —
  only a real instance has one, and an unrelated process holding that pid does
  not.

Nothing is installed at login unless you ask. `autostart` writes an XDG desktop
entry on Linux and an `HKCU\…\Run` value on Windows, and both name the
interpreter by its full path — a login session's `PATH` is not the shell's, and
a virtualenv is on neither.

Run from a checkout rather than an install, the entry also has to say where the
code is. `python -m rumble_rank` only works from a checkout because the current
directory happens to be one, and a login session starts in your home directory:
the entry carries `PYTHONPATH` on Linux, and points at a two-line launcher
beside the state directory on Windows, where a `Run` value has nowhere to put a
working directory.

**At login, not at boot.** Both mechanisms run when you log in, which is what a
tray icon needs — there is no session to put an icon in before that. To record
without logging in at all, use a systemd *system* unit on Linux or a Task
Scheduler task with an "At startup" trigger on Windows; recording works
headlessly, but nothing running before a session exists can show a tray icon.

A systemd user unit is also included, if you would rather have one:

```bash
mkdir -p ~/.config/systemd/user
cp packaging/systemd/rumble-rank.service ~/.config/systemd/user/
# edit ExecStart to point at your AppImage
systemctl --user daemon-reload
systemctl --user enable --now rumble-rank
```

### The tray icon

Running with a desktop around it, the app puts an icon in the system tray: left
click opens it, hover says what is recording, and right click gets a menu with
that same line, both tabs, and Quit.

There is no dependency behind this. A tray icon on a modern Linux desktop is
not a window — it is a D-Bus service the panel talks to, and on KDE under
Wayland the older XEmbed tray does not exist at all. Every normal way of
speaking D-Bus from Python is a package this project does not have, so
`rumble_rank/dbus.py` is the wire protocol itself over the session bus socket:
authentication, marshalling with its alignment rules, method dispatch, signals.
`rumble_rank/tray.py` puts `org.kde.StatusNotifierItem` and
`com.canonical.dbusmenu` on top of it.

The icon is drawn in code rather than shipped as a file, because the protocol
hands pixels over anyway — three ascending bars, with a red dot while something
is recording. The panel is never asked to poll: when the recording state
changes the item emits `NewToolTip` and `NewIcon`, the menu emits
`LayoutUpdated`, and the panel comes back for the new values.

Windows 11 hides every tray icon it has not seen before, so a background app's
first run looks exactly like one that failed to start. Rumble Rank asks to be
shown: once the shell has accepted the icon it finds its own entry under
`HKCU\Control Panel\NotifyIconSettings` — matched by the executable path
recorded inside it, since the subkey is named by an undocumented hash — and
sets `IsPromoted`. You can still drag it back into the overflow, and it will
stay there.

On Windows the same icon goes up through `Shell_NotifyIcon`, which needs a real
window: the shell delivers clicks to a window procedure, so a program with no
windows cannot have a tray icon at all. `rumble_rank/wintray.py` makes one that
is never shown and pumps its messages on a dedicated thread. The icon is the
same drawing, with its bytes swapped to the order a Windows bitmap wants.

A desktop with no tray on it is a fact, not a failure. If there is no session
bus, nothing owning `org.kde.StatusNotifierWatcher`, or no shell to accept the
icon, the server says so once and carries on serving without one.

**GNOME and Ubuntu.** GNOME removed the tray: a stock GNOME session has no
`StatusNotifierWatcher` on the bus at all, and Rumble Rank reports
`tray  no icon — this desktop has no system tray` and keeps recording. Ubuntu
ships the AppIndicator extension, which provides one, and the icon appears in
the top bar as it does anywhere else. On another distribution's GNOME, install
it:

```bash
sudo apt install gnome-shell-extension-appindicator   # Debian
gnome-extensions enable ubuntu-appindicators@ubuntu.com
```

The extension only loads at the start of a session, so log out and back in
rather than expecting it to appear.

Two things about GNOME are worth knowing, because they decided how the icon is
built. It asks for more of the protocol than KDE does — `Introspect`,
`Properties.Get`, `GetGroupProperties` and `AboutToShow`, none of which KDE ever
calls — and panels in the AppIndicator family look up a *named* icon in the
theme rather than reading the pixels handed over on D-Bus. So the icon is
written into `~/.local/share/icons/hicolor` as a PNG as well as being sent as a
pixmap, and the name is only claimed once the file is really there: a panel that
cannot find a named icon shows a gap rather than falling back.

---

## Install Lite — extension and bookmarklet

Full is the easy path — it proxies Rumble for you, so nothing else is needed.
Lite exists because it can read Rumble directly, without a running server.

<details>
<summary><strong>Load as an unpacked Chrome extension</strong></summary>

This is not on the Chrome Web Store; you load the folder yourself.

1. Open `chrome://extensions` (Edge: `edge://extensions`, Brave: `brave://extensions`).
2. Turn on **Developer mode**, top right.
3. Click **Load unpacked** and select the **`rumble_rank/web`** folder — the one that directly contains `manifest.json`.
4. Click the puzzle-piece Extensions icon, pin **Rumble Rank**, then click its toolbar icon.

Don't move or rename the folder afterwards, or Chrome disables the extension.
After changing files, hit the reload arrow on `chrome://extensions`, then reopen the tab.

Chrome will warn about developer-mode extensions on startup — expected, choose to keep them.
It will also ask for access to `rumble.com`; ranking cannot fetch the live list without it.

To get the JSON API alongside Lite, start `python3 -m rumble_rank` and leave
**Publish to local API** ticked in the ranker tab. An extension cannot open a
port itself. Chat activity then follows the tracked stream too, since Full is
the piece holding that connection.

</details>

<details>
<summary><strong>Load in Firefox</strong></summary>

1. Open `about:debugging#/runtime/this-firefox`.
2. **Load Temporary Add-on…**
3. Choose `manifest.json` inside `rumble_rank/web`.

Temporary add-ons are removed when Firefox quits; load it again next time.

</details>

<details>
<summary><strong>Bookmarklet</strong></summary>

Open the app, then drag **Rank on Rumble** from the footer to your bookmarks bar.
Open a livestream on rumble.com and click it. Because it runs *on* rumble.com,
`/browse/live` is same-origin and no server or extension is needed.

</details>

---

## Why a server at all?

Rumble sends no CORS headers on the pages that hold the live catalog, so a plain
webpage can't read them:

| Surface | Readable from a random website? |
| --- | --- |
| `GET /browse/live?page=N` (the catalog) | **No** |
| Stream page HTML | **No** |
| `GET wn0.rumble.com/service.php?name=video.watching-now` | Yes |
| `GET /embedJS/u3/?request=video&ver=2&v=` | Yes |

Three ways around it, and this project ships all three: the local app proxies
Rumble, the extension gets `host_permissions`, and the bookmarklet runs
same-origin.

Rumble's official [Live Stream API](https://rumble.support/help/how-to-use-rumble-s-live-stream-api)
is keyed to *your own* stream and cannot list anyone else's, which is why none of
this uses it.

---

## Building the releases

Both packages build **from Linux**. The Windows launcher cross-compiles with
MinGW-w64; the experimental MSI uses `wixl` from msitools.

```bash
scripts/build-appimage.sh    # → dist/Rumble_Rank-<version>-x86_64.AppImage   (~20 MB)
scripts/build-windows.sh     # → dist/RumbleRank-<version>-win64.zip
```

**AppImage** bundles a manylinux CPython via
[python-appimage](https://github.com/niess/python-appimage), so it runs on any
glibc 2.17+ x86_64 Linux with no Python installed. Build dependencies go into a
throwaway venv under `build/`. Override the interpreter with
`PYTHON_VERSION=3.11 scripts/build-appimage.sh`.

**Windows** uses the official python.org
[embeddable distribution](https://docs.python.org/3/using/windows.html#the-embeddable-package)
— a relocatable CPython that needs no separate runtime installation. Install
`mingw-w64`, `zip`, `unzip`, and `wget` on the Linux build machine;
Python 3 is also required. The download is pinned by SHA256; building against a
non-pinned `PYTHON_VERSION` skips verification and says so.

The default build produces a portable ZIP and its SHA256 checksum file.
`WINDOWS_CC` and `WINDOWS_RC` can override the compiler paths. Building does
not publish files to Releases.

To build the experimental MSI from an existing ZIP without modifying it,
install `wixl` 0.106 or later and `wixl-data`, then run:

```bash
python3 scripts/build-windows-msi.py dist/RumbleRank-<build>-win64.zip
```

This creates a neighboring `.msi` and `.msi.sha256`. `WIXL` and `WIXL_EXTDIR`
can override the compiler and its extension directory. MSI releases need a
new three-part product version for each upgrade. The `--version` override is
for upgrade testing; it changes installer metadata, not the bundled app.

The previous NSIS build is retained for investigation only:
`PORTABLE_ONLY=0 scripts/build-windows.sh` additionally requires `nsis` and
creates a Setup EXE. It is not the current distribution recommendation.

Windows binaries are currently unsigned. SmartScreen may warn on first run.
Release validation should include a clean Windows 10/11 account with no Python
installed, plus upgrade and uninstall checks with existing recordings.

---

## Layout

```
rumble_rank/
  cli.py            argument parsing, browser launch, signal handling
  server.py         HTTP server, Rumble proxy, JSON API
  daemon.py         detaching, pid files, the login entry
  dbus.py           the D-Bus wire protocol, by hand
  tray.py           the tray icon and its menu, on top of dbus.py
  wintray.py        the same icon on Windows, through Shell_NotifyIcon
  windows_launcher.py  quiet desktop startup and repeat-launch handling
  web/              UI + extension — one copy of every asset
    index.html  app.js  app.css
    manifest.json  background.js     load this folder as the extension
    icons/
packaging/
  appimage/         AppImage recipe (desktop entry, entrypoint)
  windows/          native launcher and per-user NSIS installer
  systemd/          user service unit
scripts/
  build-appimage.sh build-windows.sh
  run-dev.sh
  Rumble Rank.bat
```

---

## License

[MIT](LICENSE). Not affiliated with, endorsed by, or connected to Rumble.
It reads only public pages, at the same rate a person clicking through them would.
