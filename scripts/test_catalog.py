#!/usr/bin/env python3
"""Tests for the server-side catalog reader.

Rumble's listings are parsed twice — once in web/app.js for the page, once in
rumble_rank/catalog.py for headless recording — so the tests that matter are the
ones that check both against the same saved page. Pass a directory of fixtures
to run those:

    python3 scripts/test_catalog.py [fixture-dir]

Expected fixtures (whatever subset exists is used): live.html (a /browse/live
page), stream.html (a livestream page), cat.html (a /category/<slug> page).
Without them the unit tests still run.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rumble_rank import catalog as C  # noqa: E402

FAILURES = 0
ROOT = Path(__file__).resolve().parent.parent


def ok(name: str, cond: bool, extra: object = None) -> None:
    global FAILURES
    print(f"{'ok  ' if cond else 'FAIL'} {name}" + ("" if cond or extra is None else f"  -> {extra!r}"))
    if not cond:
        FAILURES += 1


# --- numbers as Rumble writes them -------------------------------------------

for text, expect in (
    ("1,234", 1234),
    ("1.2K", 1200),
    ("3.4M", 3400000),
    ("42", 42),
    ("  7  ", 7),
    ("", None),
    (None, None),
    ("no digits", None),
):
    ok(f"parses {text!r:12} as {expect}", C.parse_human_number(text) == expect,
       C.parse_human_number(text))

# --- slugs --------------------------------------------------------------------

ok("slug from a full url", C.slug_from_url("https://rumble.com/v7ein4w-wheel-spin.html") == "v7ein4w")
ok("slug from a relative url", C.slug_from_url("/v7ein4w-wheel-spin.html") == "v7ein4w")
ok("slug from a bare slug", C.slug_from_url("v7ein4w") == "v7ein4w")
ok("no slug from a category", C.slug_from_url("/category/gaming") is None)
ok("no slug from nothing", C.slug_from_url("") is None)
ok("relative urls become absolute", C.absolute_url("/v1.html") == "https://rumble.com/v1.html")
ok("absolute urls are left alone", C.absolute_url("https://x.test/a") == "https://x.test/a")

# --- ranking ------------------------------------------------------------------

cards = [
    {"video_id": 1, "slug": "v1", "watching_now": 900},
    {"video_id": 2, "slug": "v2", "watching_now": 500},
    {"video_id": 3, "slug": "v3", "watching_now": 100},
]
ok("top of the list is #1", C.rank_in(cards, 1, 900)["rank"] == 1)
ok("middle is #2", C.rank_in(cards, 2, 500)["rank"] == 2)
ok("bottom is #3", C.rank_in(cards, 3, 100)["rank"] == 3)
ok("the field is the field", C.rank_in(cards, 2, 500)["catalog_size"] == 3)
# Exact viewers beat the number printed on the card, which lags.
ok("a fresher count re-ranks", C.rank_in(cards, 3, 950)["rank"] == 1, C.rank_in(cards, 3, 950))
# A stream Rumble has not listed yet still gets a position, and enlarges the field.
missing = C.rank_in(cards, 99, 600)
ok("an unlisted stream is placed by viewers", missing["rank"] == 2, missing)
ok("...and counted in the field", missing["catalog_size"] == 4, missing)
ok("...and known to be unlisted", missing["found"] is False)
ok("no viewers, no rank", C.rank_in(cards, 99, None)["rank"] is None)
ok("an empty catalog ranks nobody", C.rank_in([], 1, 5)["rank"] == 1)

# --- paging --------------------------------------------------------------------

def card(video_id: int, slug: str, watching: str, live: bool = True) -> str:
    """A card shaped like Rumble's: the live marker is a child, not a class."""
    return (
        f'<div class="videostream thumbnail__grid-item" data-video-id="{video_id}">'
        f'<a class="videostream__link" href="/{slug}.html"></a>'
        + ('<span class="videostream__status videostream__status--live">LIVE</span>' if live else "")
        + f'<span class="videostream__number"> {watching} </span></div>'
    )


PAGES = {
    "https://rumble.com/browse/live": (
        200,
        card(1, "v1-a", "10") + card(9, "v9-off", "3", live=False) + '<link rel="next" href="?page=2">',
    ),
    "https://rumble.com/browse/live?page=2": (200, card(2, "v2-b", "5")),
}
seen_urls = []


def fake(url):
    seen_urls.append(url)
    return PAGES.get(url, (404, ""))


walked = C.walk("/browse/live", C.parse_live_cards, fake, pause=0)
ok("follows rel=next", [c["video_id"] for c in walked] == [1, 2], walked)
ok("...and stops when it runs out", len(seen_urls) == 2, seen_urls)
ok("a card that is not live is skipped", all(c["video_id"] != 9 for c in walked), walked)
ok("...and the live ones keep their counts", [c["watching_now"] for c in walked] == [10, 5], walked)

seen_urls.clear()
ok("a 404 ends the walk", C.walk("/browse/nothing", C.parse_live_cards, fake, pause=0) == [])

repeated = {"https://rumble.com/browse/live": (200, card(1, "v1-a", "10") + '<link rel="next">'),
            "https://rumble.com/browse/live?page=2": (200, card(1, "v1-a", "10"))}
ok("the same card twice is counted once",
   len(C.walk("/browse/live", C.parse_live_cards, lambda u: repeated.get(u, (404, "")), pause=0)) == 1)

# A page that fails once is tried again: a listing that ends wherever the
# network hiccupped ranks a stream against a fraction of the field.
flaky = {"calls": 0}


def flaky_fetch(url):
    if url.endswith("page=2"):
        flaky["calls"] += 1
        if flaky["calls"] == 1:
            return 500, ""
    return PAGES.get(url, (404, ""))


retried = C.walk("/browse/live", C.parse_live_cards, flaky_fetch, pause=0)
ok("a page that fails once is retried", [c["video_id"] for c in retried] == [1, 2], retried)
ok("...and the walk counts as complete", retried.complete is True)

hard_fail = {"https://rumble.com/browse/live": PAGES["https://rumble.com/browse/live"]}
truncated = C.walk("/browse/live", C.parse_live_cards,
                   lambda u: hard_fail.get(u, (500, "")), pause=0)
ok("a page that keeps failing ends the walk", len(truncated) == 1, truncated)
ok("...and the walk knows it is partial", truncated.complete is False)
ok("running out of pages is not partial",
   C.walk("/browse/live", C.parse_live_cards,
          lambda u: hard_fail.get(u, (404, "")), pause=0).complete is True)
ok("a catalog is still just a list", isinstance(truncated, list) and truncated[0]["video_id"] == 1)

# --- watching-now ---------------------------------------------------------------

live = C.watching_now(1, lambda url: {"data": {"video_id": 1, "num_watching_now": 42, "livestream_status": 2, "ls_streamed_on_ts": 99}})
ok("reads viewers", live["viewers"] == 42)
ok("knows it is live", live["is_live"] is True)
ok("carries the start time", live["streamed_on_ts"] == 99)
ended = C.watching_now(1, lambda url: {"data": {"num_watching_now": 0, "livestream_status": 0}})
ok("knows it ended", ended["is_live"] is False)
ok("an empty answer is None", C.watching_now(1, lambda url: {}) is None)


def boom(url):
    raise OSError("network down")


ok("a failed call is None, not a crash", C.watching_now(1, boom) is None)

# A stream that has ended is not answered with silence: the service returns a
# 409 whose body says so. Read as no answer, that is indistinguishable from the
# network being down, and the recording is never retired.
gone = C.watching_now(444001052, lambda url: {
    "errors": [{"code": "409", "message": "Live stream not found", "type": "generic"}]})
ok("'live stream not found' is an answer", gone is not None, gone)
ok("...and the answer is that it ended", gone["is_live"] is False, gone)
ok("...explicitly, not by omission", gone["gone"] is True, gone)
ok("...and it keeps the id it was asked about", gone["video_id"] == 444001052, gone)
ok("an error that is not about a missing stream is still no answer",
   C.watching_now(1, lambda url: {"errors": [{"code": "500", "message": "oops"}]}) is None)
ok("an error with neither code nor message is no answer",
   C.watching_now(1, lambda url: {"errors": [{}]}) is None)
ok("a message alone is enough", C.watching_now(1, lambda url: {
    "errors": [{"message": "Live stream not found"}]})["gone"] is True)

# ...and the 409 arrives as an HTTP status too, so the body is never reached by
# the ordinary path. This is the whole bug: raised and swallowed as a failure,
# an ended stream reads exactly like a network outage.
import io  # noqa: E402
import urllib.error  # noqa: E402
import urllib.request  # noqa: E402

BODY = b'{"errors":[{"code":"409","message":"Live stream not found","type":"generic"}]}'
real_urlopen = urllib.request.urlopen


def refuse(status, body):
    def opener(request, **kwargs):
        raise urllib.error.HTTPError(
            "https://wn0.rumble.com/", status, "Conflict", {}, io.BytesIO(body))
    return opener


try:
    urllib.request.urlopen = refuse(409, BODY)
    raised = C.watching_now(444001052)
    ok("a 409 status is read, not swallowed", raised is not None, raised)
    ok("...and says the stream ended", raised and raised["gone"] is True, raised)

    urllib.request.urlopen = refuse(409, b"not json at all")
    ok("a 409 with an unreadable body is still a 409",
       (C.watching_now(1) or {}).get("gone") is True)

    urllib.request.urlopen = refuse(503, b"upstream down")
    ok("a 503 is a failure, not an ending", C.watching_now(1) is None)
finally:
    urllib.request.urlopen = real_urlopen

# --- the two implementations must agree ------------------------------------------

fixtures = Path(sys.argv[1]) if len(sys.argv) > 1 else None
if not fixtures or not fixtures.is_dir():
    print("\n(no fixture directory given — skipping the cross-check against web/app.js)")
else:
    def via_js(fn: str, path: Path, url: str = "") -> object:
        """Run the page's own parser over the same file."""
        script = f"""
        const fs = require("fs");
        const loc = {{ hostname: "127.0.0.1", protocol: "http:" }};
        const g = {{ location: loc }};
        new Function("window", "location", fs.readFileSync({json.dumps(str(ROOT / "rumble_rank/web/app.js"))}, "utf8"))(g, loc);
        const html = fs.readFileSync({json.dumps(str(path))}, "utf8");
        console.log(JSON.stringify(g.RumbleRank.{fn}(html{", " + json.dumps(url) if url else ""})));
        """
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=60)
        if out.returncode != 0:
            raise RuntimeError(out.stderr[:400])
        return json.loads(out.stdout)

    live_page = fixtures / "live.html"
    if live_page.exists():
        mine = C.parse_live_cards(live_page.read_text(encoding="utf-8", errors="replace"))
        theirs = via_js("parseLiveCards", live_page)
        ok("same number of live cards", len(mine) == len(theirs), [len(mine), len(theirs)])
        ok("same ids, in the same order",
           [c["video_id"] for c in mine] == [c["video_id"] for c in theirs])
        ok("same viewer counts",
           [c["watching_now"] for c in mine] == [c["watching_now"] for c in theirs],
           [(a["video_id"], a["watching_now"], b["watching_now"])
            for a, b in zip(mine, theirs) if a["watching_now"] != b["watching_now"]][:4])
        ok("same slugs", [c["slug"] for c in mine] == [c["slug"] for c in theirs])
        ok("the fixture actually had cards", len(mine) > 20, len(mine))

    cat_page = fixtures / "cat.html"
    if cat_page.exists():
        mine = C.parse_category_cards(cat_page.read_text(encoding="utf-8", errors="replace"))
        theirs = via_js("parseCategoryGrid", cat_page)
        ok("same category entries", len(mine) == len(theirs), [len(mine), len(theirs)])
        ok("same category ids", [c["video_id"] for c in mine] == [c["video_id"] for c in theirs])
        ok("same category viewer counts",
           [c["watching_now"] for c in mine] == [c["watching_now"] for c in theirs])

    stream_page = fixtures / "stream.html"
    if stream_page.exists():
        html = stream_page.read_text(encoding="utf-8", errors="replace")
        mine = C.parse_stream_page(html, "https://rumble.com/v1.html")
        theirs = via_js("parseStreamPage", stream_page, "https://rumble.com/v1.html")
        for field in ("video_id", "chat_id", "chat_api", "slug",
                      "primary_category_slug", "secondary_category_slug", "likes"):
            ok(f"same {field}", mine[field] == theirs[field], [mine[field], theirs[field]])
        ok("same channel", mine["channel_name"] == theirs["channel_name"],
           [mine["channel_name"], theirs["channel_name"]])
        ok("a title was found", bool(mine["title"]), mine["title"])

print()
print("FAILED" if FAILURES else "all passed")
sys.exit(1 if FAILURES else 0)
