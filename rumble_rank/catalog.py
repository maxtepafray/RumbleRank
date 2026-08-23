#!/usr/bin/env python3
"""Reading Rumble's live listings from the server, so a recording does not need
a browser open to keep its rank up to date.

The page in `web/app.js` has always done this walk itself. It still does — this
is a second implementation, not a replacement, and the duplication is the price
of recording with nothing open. It is kept as small as that job allows: the
timeline stores a global rank, the size of the field, and a rank per category,
so only the parts of a card that decide those are read here. Titles, thumbnails,
likes, editor picks and viewer histograms stay with the page.

Rumble's markup will drift. When it does, this notices in the most obvious way
available — a walk that suddenly parses nothing — and `scripts/test_catalog.py`
checks both implementations against the same saved pages so they cannot quietly
disagree.
"""

from __future__ import annotations

import json
import re
import ssl
import time
import urllib.error
import urllib.request

from rumble_rank import agent

BASE = "https://rumble.com"
WATCHING_NOW = "https://wn0.rumble.com/service.php?name=video.watching-now"
#: The page stops here too; a listing longer than this is a bug somewhere else.
MAX_PAGES = 80
FETCH_TIMEOUT = 25
#: Rumble is being walked a page at a time; do not hammer it.
PAGE_PAUSE = 0.15

_SSL = ssl.create_default_context()

CARD_SPLIT = re.compile(r'class="videostream thumbnail__grid-{1,2}item"')
LIVE_MARK = re.compile(r"videostream__status--live")
VIDEO_ID = re.compile(r'data-video-id="(\d+)"')
CARD_HREF = re.compile(
    r'class="(?:videostream__link|title__link)[^"]*"[^>]*href="([^"]+)"', re.I
)
WATCHING = re.compile(r'class="videostream__number">\s*([^<]+)', re.I)
CARD_TITLE = re.compile(r'class="thumbnail__title[^"]*"[^>]*title="([^"]*)"', re.I)
CHANNEL_HREF = re.compile(r'class="channel__link[^"]*"[^>]*href="([^"]+)"', re.I)
CHANNEL_NAME = re.compile(r'class="channel__name[^"]*"[^>]*title="([^"]*)"', re.I)
NEXT_PAGE = re.compile(r'rel=["\']?next["\']?', re.I)
PAGE_SLUG = re.compile(
    r"^(?:https?://(?:www\.)?rumble\.com/)?(v(?!ideos)[0-9a-z]+)(?:-[^/?#]*)?(?:\.html)?(?:[?#].*)?$",
    re.I,
)
CATEGORY_GRID = re.compile(r'<rum-videos-grid\b[^>]*collection="category\.videos"', re.I)
CATEGORY_TAG = re.compile(
    r'<a href=([^\s>]+) class="video-category-tag([^"]*)">\s*([^<]+)', re.I
)
STREAM_VIDEO_ID = re.compile(r"video_id:\s*(\d+)")
LIKES = re.compile(r'data-js="rumbles_up_votes">\s*([^<]+)', re.I)
CHAT_ARGS = re.compile(r'RumbleChat\(\s*["\']([^"\']+)["\']\s*,\s*["\'][^"\']*["\']\s*,\s*(\d+)', re.I)
#: The page prefers the h1 and falls back to og:title, whose attributes appear
#: in either order; match the same two, the same way round.
TITLE_H1 = re.compile(r'<h1 class="h1">\s*([\s\S]*?)\s*</h1>', re.I)
TITLE_META = re.compile(r'og:title["\']?[^>]*?content=["\']([^"\']+)', re.I)
CHANNEL = re.compile(r'class="media-heading-name[^"]*">\s*([\s\S]*?)\s*</div>', re.I)
CHANNEL_PAGE_HREF = re.compile(r'class="media-by--a"[^>]*href="([^"]+)"', re.I)
CANONICAL = re.compile(r'<link\s+rel=["\']canonical["\']\s+href=["\']([^"\']+)', re.I)
HUMAN_NUMBER = re.compile(r"^([+-]?(?:\d+\.?\d*|\.\d+))([kmb])?$", re.I)
TAGS = re.compile(r"<[^>]+>")


def parse_human_number(text: object) -> int | None:
    """"1.2K" -> 1200. Same shapes the page handles, same answers."""
    if text is None:
        return None
    raw = unescape(str(text)).strip().replace(",", "").replace(" ", "")
    raw = re.sub(r"\s", "", raw)
    if not raw:
        return None
    found = HUMAN_NUMBER.match(raw)
    if not found:
        digits = re.sub(r"[^\d.]", "", raw)
        return round(float(digits)) if digits else None
    scale = {"": 1, "k": 1e3, "m": 1e6, "b": 1e9}[(found.group(2) or "").lower()]
    return round(float(found.group(1)) * scale)


def unescape(text: str) -> str:
    for entity, char in (
        ("&amp;", "&"),
        ("&lt;", "<"),
        ("&gt;", ">"),
        ("&quot;", '"'),
        ("&#39;", "'"),
        ("&nbsp;", " "),
    ):
        text = text.replace(entity, char)
    return text


def slug_from_url(url: object) -> str | None:
    text = str(url or "").strip()
    found = PAGE_SLUG.match(text)
    if not found and "/" in text:
        found = PAGE_SLUG.match(text.rsplit("/", 1)[-1])
    return found.group(1).lower() if found else None


def absolute_url(href: object) -> str:
    text = str(href or "")
    if text.startswith("http"):
        return text
    return f"{BASE}{text}" if text.startswith("/") else f"{BASE}/{text}"


def fetch_text(url: str, opener=None) -> tuple[int, str]:
    """(status, body). A 404 is a fact about the listing, not a failure."""
    if opener is not None:
        return opener(url)
    request = urllib.request.Request(url, headers=agent.headers())
    try:
        with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT, context=_SSL) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""


def parse_live_cards(html: str) -> list[dict]:
    """The live cards on /browse/live, as {video_id, slug, watching_now}."""
    starts = [m.start() for m in CARD_SPLIT.finditer(html)]
    cards = []
    for i, start in enumerate(starts):
        block = html[start : starts[i + 1] if i + 1 < len(starts) else len(html)]
        if not LIVE_MARK.search(block):
            continue
        video_id = VIDEO_ID.search(block)
        href = CARD_HREF.search(block)
        if not video_id or not href:
            continue
        watching = WATCHING.search(block)
        title = CARD_TITLE.search(block)
        channel_href = CHANNEL_HREF.search(block)
        channel_name = CHANNEL_NAME.search(block)
        cards.append(
            {
                "video_id": int(video_id.group(1)),
                "slug": slug_from_url(href.group(1)) or "",
                "url": absolute_url(href.group(1)),
                # Enough to name a stream the moment a watched channel goes
                # live, without waiting for its first rank to read the page.
                "title": unescape(title.group(1)) if title else "",
                "watching_now": parse_human_number(watching.group(1)) or 0 if watching else 0,
                # Who is streaming, so a watched channel can be spotted in the
                # same walk that ranks everything else.
                "channel_url": absolute_url(channel_href.group(1)) if channel_href else "",
                "channel_name": unescape(channel_name.group(1)) if channel_name else "",
            }
        )
    return cards


def _extract_json_object(html: str, start: int) -> dict | None:
    """The object inside the <script type="application/json"> at `start`."""
    opening = html.find(">", start)
    if opening < 0:
        return None
    closing = html.find("</script>", opening)
    if closing < 0:
        return None
    try:
        loaded = json.loads(html[opening + 1 : closing].strip())
    except json.JSONDecodeError:
        return None
    return loaded if isinstance(loaded, dict) else None


def parse_category_cards(html: str) -> list[dict]:
    """The live entries in a category page's grid, which is JSON, not markup."""
    grid = CATEGORY_GRID.search(html)
    if not grid:
        return []
    script = html.find('<script type="application/json">', grid.start())
    if script < 0:
        return []
    data = _extract_json_object(html, script)
    cards = []
    for item in (data or {}).get("items") or []:
        if not isinstance(item, dict):
            continue
        if item.get("object_type") and item.get("object_type") != "video":
            continue
        if not (item.get("live") is True or item.get("livestream_status") == 2):
            continue
        cards.append(
            {
                "video_id": int(item.get("id") or 0),
                "slug": slug_from_url(item.get("relative_url") or item.get("url")) or "",
                "watching_now": int(item.get("watching_now") or 0),
            }
        )
    return cards


#: A channel's live tab is a JSON grid like a category page's.
CHANNEL_GRID = re.compile(r"<rum-videos-grid\b", re.I)
#: Rumble's livestream_status: 0 finished, 1 waiting to start, 2 live.
STATUS_ENDED = 0
STATUS_WAITING = 1
STATUS_LIVE = 2


def parse_channel_streams(html: str) -> list[dict]:
    """A channel's streams, including ones that have not started yet.

    The live tab is the only place a scheduled stream shows up at all — the
    live catalog cannot know about it, because it is not live — so this is what
    makes catching a pre-stream possible.
    """
    grid = CHANNEL_GRID.search(html)
    if not grid:
        return []
    script = html.find('<script type="application/json">', grid.start())
    if script < 0:
        return []
    data = _extract_json_object(html, script)
    streams = []
    for item in (data or {}).get("items") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        status = item.get("livestream_status")
        if status not in (STATUS_WAITING, STATUS_LIVE):
            continue
        relative = item.get("relative_url") or item.get("url") or ""
        streams.append(
            {
                "video_id": int(item["id"]),
                "title": item.get("title") or "",
                "url": item.get("url") or absolute_url(relative),
                "slug": slug_from_url(relative) or "",
                "livestream_status": status,
                "is_live": status == STATUS_LIVE,
                "waiting": status == STATUS_WAITING,
                "watching_now": item.get("watching_now"),
                "scheduled_on": item.get("scheduled_on"),
            }
        )
    return streams


def channel_streams(channel_url: str, opener=None) -> list[dict]:
    """What a channel has live or lined up. One small request, whatever it has."""
    base = str(channel_url or "").rstrip("/")
    if not base:
        return []
    status, html = fetch_text(f"{base}/livestreams", opener)
    if status != 200 or not html:
        # Older channels may not have the tab; the channel page carries the
        # same grid.
        status, html = fetch_text(base, opener)
        if status != 200 or not html:
            return []
    return parse_channel_streams(html)


def parse_stream_page(html: str, url: str = "") -> dict:
    """What the recorder needs off a stream page: who it is and where it is filed."""
    page_url = (url or "").split("?")[0]
    canonical = CANONICAL.search(html)
    if canonical:
        page_url = canonical.group(1)
    video_id = STREAM_VIDEO_ID.search(html)
    chat = CHAT_ARGS.search(html)
    likes = LIKES.search(html)
    title = TITLE_H1.search(html) or TITLE_META.search(html)
    channel = CHANNEL.search(html)
    channel_href = CHANNEL_PAGE_HREF.search(html)
    primary = secondary = None
    primary_label = secondary_label = None
    for href, classes, label in CATEGORY_TAG.findall(html):
        slug = href.strip("\"'").rsplit("/", 1)[-1].split("?")[0]
        name = unescape(label).strip()
        if "primary" in classes and not primary:
            primary, primary_label = slug, name
        elif "secondary" in classes and not secondary:
            secondary, secondary_label = slug, name
    return {
        "url": page_url,
        "slug": slug_from_url(page_url) or "",
        "video_id": int(video_id.group(1)) if video_id else None,
        "chat_id": int(chat.group(2)) if chat else (int(video_id.group(1)) if video_id else None),
        "chat_api": chat.group(1) if chat else None,
        "title": unescape(TAGS.sub("", title.group(1))).strip() if title else "",
        "channel_name": unescape(TAGS.sub("", channel.group(1))).strip() if channel else "",
        # Which channel this belongs to, so a recording can be matched to a
        # watched channel however it came to be recorded.
        "channel_url": absolute_url(channel_href.group(1)) if channel_href else "",
        "likes": parse_human_number(likes.group(1)) if likes else None,
        "primary_category_slug": primary,
        "primary_category": primary_label,
        "secondary_category_slug": secondary,
        "secondary_category": secondary_label,
    }


def watching_now(video_id: object, opener=None) -> dict | None:
    """Exact viewers and whether it is still going, from the same service the page uses."""
    url = f"{WATCHING_NOW}&video_id={int(video_id)}"
    try:
        if opener is not None:
            payload = opener(url)
        else:
            request = urllib.request.Request(url, headers=agent.headers("application/json"))
            with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT, context=_SSL) as response:
                payload = json.loads(response.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as refused:
        # The 409 that says "Live stream not found" is an answer, and the body
        # explains itself; anything else is a failure. Read it either way and
        # let the error handling below decide which this is.
        try:
            payload = json.loads(refused.read().decode("utf-8", "replace"))
        except (OSError, ValueError):
            payload = {"errors": [{"code": str(refused.code)}]} if refused.code in (404, 409) else None
    except (OSError, ValueError):
        return None
    data = (payload or {}).get("data")
    if not data:
        # A stream that has ended is not answered with silence but with an
        # error object, and a 200 carrying it:
        #   {"errors":[{"code":"409","message":"Live stream not found"}]}
        # Read as no answer, that is indistinguishable from the network being
        # down, and a recording that has finished is never retired.
        for error in (payload or {}).get("errors") or []:
            code = str((error or {}).get("code") or "")
            message = str((error or {}).get("message") or "").lower()
            if code in {"404", "409"} or "not found" in message:
                return {
                    "video_id": int(video_id),
                    "viewers": 0,
                    "livestream_status": STATUS_ENDED,
                    "is_live": False,
                    "streamed_on_ts": None,
                    "gone": True,
                }
        return None
    status = data.get("livestream_status")
    return {
        "video_id": int(data.get("video_id") or video_id),
        "viewers": int(data.get("num_watching_now") or data.get("viewer_count") or 0),
        "livestream_status": status,
        "is_live": status == 2,
        "streamed_on_ts": data.get("ls_streamed_on_ts"),
    }


class Catalog(list):
    """A walked listing, which knows whether it is all of one.

    A list everywhere it is used, so nothing has to care — except the one
    caller that must: a rank measured against a walk that stopped early is
    wrong, and quietly flattering.
    """

    complete = True
    pages = 0


def walk(path: str, parser, opener=None, pause: float = PAGE_PAUSE) -> Catalog:
    """Page through a listing until it stops offering a next one.

    A page that fails is tried again before giving up, because the alternative
    is a listing that ends wherever the network hiccupped — and a stream ranked
    against a fifth of the field looks like it is doing five times better than
    it is.
    """
    seen = set()
    cards = Catalog()
    for page in range(1, MAX_PAGES + 1):
        joiner = "&" if "?" in path else "?"
        url = f"{BASE}{path}" if page == 1 else f"{BASE}{path}{joiner}page={page}"
        status, html = fetch_text(url, opener)
        if status != 200 or not html:
            if pause:
                time.sleep(pause)
            status, html = fetch_text(url, opener)
        if status != 200 or not html:
            # A 404 is the end of the listing; anything else is a walk cut short.
            cards.complete = status == 404
            break
        found = parser(html)
        if not found:
            break
        cards.pages = page
        for card in found:
            if card["video_id"] in seen:
                continue
            seen.add(card["video_id"])
            cards.append(card)
        if not NEXT_PAGE.search(html):
            break
        if pause:
            time.sleep(pause)
    return cards


def live_catalog(opener=None, pause: float = PAGE_PAUSE) -> Catalog:
    return walk("/browse/live", parse_live_cards, opener, pause)


def category_catalog(slug: str, opener=None, pause: float = PAGE_PAUSE) -> Catalog:
    return walk(f"/category/{slug}", parse_category_cards, opener, pause)


#: Buckets for "how big is a live stream, typically" — the same shape the page
#: uses for its viewer-mix charts, so the two tell the same story.
CLIMATE_BUCKETS = (
    (0, 0), (1, 2), (3, 5), (6, 10), (11, 25), (26, 50), (51, 100),
    (101, 250), (251, 500), (501, 1000), (1001, 2500), (2501, None),
)


def climate(cards: list[dict], now: float | None = None) -> dict:
    """What livestreaming as a whole looks like at this moment.

    Everything here comes off a walk that was happening anyway, so the weather
    costs nothing beyond the arithmetic.
    """
    counts = sorted((card.get("watching_now") or 0) for card in cards)
    total = sum(counts)
    live = len(counts)
    buckets = [0] * len(CLIMATE_BUCKETS)
    for value in counts:
        for i, (low, high) in enumerate(CLIMATE_BUCKETS):
            if value >= low and (high is None or value <= high):
                buckets[i] += 1
                break

    def at(fraction: float) -> int:
        if not counts:
            return 0
        return counts[min(len(counts) - 1, int(fraction * (len(counts) - 1)))]

    watched = [c for c in counts if c > 0]
    return {
        "t": round(now if now is not None else time.time(), 1),
        "n": live,
        "v": total,
        # A handful of streams hold most of the audience, so the middle of the
        # field and the top of it are different stories and both are worth
        # keeping.
        "md": at(0.5),
        "p9": at(0.9),
        "mx": counts[-1] if counts else 0,
        "av": round(total / live, 1) if live else 0,
        # How many are being watched by anyone at all.
        "w": len(watched),
        "b": buckets,
    }


def rank_in(cards: list[dict], video_id: object, viewers: int | None) -> dict:
    """Where a stream sits in a listing, counting from the top.

    `viewers` is the exact count from watching-now, which is fresher than the
    number printed on a card, so it is preferred when the stream is in the list
    and used to place it when it is not listed yet.
    """
    key = int(video_id or 0)
    listed = any(card["video_id"] == key for card in cards)
    mine = viewers
    if mine is None:
        for card in cards:
            if card["video_id"] == key:
                mine = card["watching_now"]
                break
    if mine is None:
        return {"rank": None, "catalog_size": len(cards), "found": listed}
    ahead = sum(
        1 for card in cards if card["video_id"] != key and (card["watching_now"] or 0) > mine
    )
    return {
        "rank": ahead + 1,
        "catalog_size": len(cards) if listed else len(cards) + 1,
        "found": listed,
    }
