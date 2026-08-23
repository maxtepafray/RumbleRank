#!/usr/bin/env python3
"""Tests for the watch list.

    python3 scripts/test_channels.py
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rumble_rank.channels import Channels, key, normalise  # noqa: E402

FAILURES = 0


def ok(name: str, cond: bool, extra: object = None) -> None:
    global FAILURES
    print(f"{'ok  ' if cond else 'FAIL'} {name}" + ("" if cond or extra is None else f"  -> {extra!r}"))
    if not cond:
        FAILURES += 1


TMP = Path(tempfile.mkdtemp(prefix="rr-chan-"))

# --- the same channel, spelled every way it appears ---------------------------
# Cards carry tracking parameters and whatever case Rumble felt like; a URL typed
# by hand has neither. Compared raw, a channel never matches itself.

SAME = [
    "https://rumble.com/c/Asmongold",
    "https://rumble.com/c/Asmongold/",
    "https://rumble.com/c/Asmongold?e9s=src_v1_cmd",
    "https://www.rumble.com/c/Asmongold",
    "http://rumble.com/c/Asmongold",
    "rumble.com/c/Asmongold",
    "/c/Asmongold",
    "c/Asmongold",
]
ok("every spelling normalises the same", len({key(u) for u in SAME}) == 1, {key(u) for u in SAME})
ok("...to a tidy url", normalise(SAME[2]) == "https://rumble.com/c/Asmongold", normalise(SAME[2]))
ok("case is ignored when matching", key("https://rumble.com/c/ASMONGOLD") == key(SAME[0]))
ok("...but kept for display", normalise("https://rumble.com/c/ASMONGOLD").endswith("ASMONGOLD"))
ok("a /user/ channel works too", normalise("https://rumble.com/user/Someone") == "https://rumble.com/user/Someone")

for bad in (
    "https://rumble.com/v7ein4w-a-stream.html",   # a video, not a channel
    "https://rumble.com/browse/live",
    "https://example.com/c/Asmongold",            # not Rumble
    "https://rumble.com/c/",
    "not a url",
    "",
    None,
):
    ok(f"refuses {str(bad)[:34]!r:38}", normalise(bad) is None)

# --- the list ------------------------------------------------------------------

path = TMP / "channels.json"
watch = Channels(path)
ok("adds a channel", watch.add("https://rumble.com/c/Asmongold?e9s=x") is not None)
ok("...once", len(watch.all()) == 1 and watch.add("https://rumble.com/c/asmongold") is not None
   and len(watch.all()) == 1, watch.all())
ok("...and refuses a video url", watch.add("https://rumble.com/v7ein4w-a.html") is None)
ok("removes a channel", watch.remove("https://rumble.com/c/ASMONGOLD/") is True)
ok("...and says so when there is nothing to remove", watch.remove("https://rumble.com/c/Nobody") is False)

watch.add("https://rumble.com/c/Asmongold", name="Asmongold")
again = Channels(path)
ok("the list survives a restart", [c["url"] for c in again.all()] == ["https://rumble.com/c/Asmongold"],
   again.all())
ok("...with its name", again.all()[0].get("name") == "Asmongold")
ok("what is written is a list", isinstance(json.loads(path.read_text()), list))

torn = TMP / "torn.json"
torn.write_text("{not json")
ok("a corrupt list is empty, not a crash", Channels(torn).all() == [])
ok("no path at all still works", Channels(None).add("https://rumble.com/c/X") is not None)

# --- spotting them in a walk ------------------------------------------------------

CARDS = [
    {"video_id": 1, "channel_url": "https://rumble.com/c/Asmongold?e9s=src_v1_cmd",
     "channel_name": "Asmongold", "title": "A stream"},
    {"video_id": 2, "channel_url": "https://rumble.com/c/Somebody", "channel_name": "Somebody"},
    {"video_id": 3, "channel_url": "", "channel_name": ""},
]
found = again.live_now(CARDS)
ok("a watched channel is spotted in the walk", len(found) == 1, found)
ok("...with the stream it is running", found[0]["card"]["video_id"] == 1)
ok("...despite the tracking parameter", found[0]["url"] == "https://rumble.com/c/Asmongold")
ok("channels nobody watches are ignored", all(f["card"]["video_id"] != 2 for f in found))
ok("a card with no channel does not crash it", all(f["card"]["video_id"] != 3 for f in found))
ok("an empty walk finds nothing", again.live_now([]) == [])
ok("an empty list finds nothing", Channels(None).live_now(CARDS) == [])

again.seen("https://rumble.com/c/asmongold", 1, "A stream", "Asmongold")
entry = again.all()[0]
ok("being seen live is remembered", entry.get("last_video_id") == "1", entry)
ok("...with what was playing", entry.get("last_title") == "A stream")
ok("...and when", entry.get("last_live_at") is not None)
again.seen("https://rumble.com/c/nobody", 9)
ok("a channel nobody watches is not added by being seen", len(again.all()) == 1)

print()
print("FAILED" if FAILURES else "all passed")
sys.exit(1 if FAILURES else 0)
