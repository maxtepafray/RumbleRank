#!/usr/bin/env python3
"""Tests for what the history endpoints serve. No sockets: the handlers are
thin wrappers over pure functions, and those are what is exercised here.

    python3 scripts/test_history_api.py
"""

from __future__ import annotations

import csv
import io
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rumble_rank import server as S  # noqa: E402
from rumble_rank.history import HistoryStore  # noqa: E402

FAILURES = 0


def ok(name: str, cond: bool, extra: object = None) -> None:
    global FAILURES
    print(f"{'ok  ' if cond else 'FAIL'} {name}" + ("" if cond or extra is None else f"  -> {extra!r}"))
    if not cond:
        FAILURES += 1


NOW = float(int(time.time()))
TMP = Path(tempfile.mkdtemp(prefix="rr-api-"))


def store(name: str) -> HistoryStore:
    return HistoryStore(TMP / name)


def series(video_id, store_, count=6, start=None):
    """A ranked point every other sample, like the real thing."""
    for i in range(count):
        point = {"t": NOW + i * 30, "v": 100 + i}
        if i % 2 == 0:
            point.update({"r": 10 - i, "n": 500, "cr": {"gaming": 4, "sea-of-stars": 2}, "cp": "gaming"})
            if start:
                point["s"] = start
        store_.record(video_id, point)


# --- one stream's payload ----------------------------------------------------

s = store("payload")
series("111", s, start=NOW - 3600)
payload = S.history_payload(s, "111", tracked="111", latest_start=NOW - 999, sample_seconds=30)
ok("serves the points", payload["count"] == 6, payload["count"])
ok("start comes from the points", payload["started_at"] == NOW - 3600, payload["started_at"])
ok("marks the tracked stream", payload["tracked"] is True)
ok("carries first and last", payload["first_at"] == NOW and payload["last_at"] == NOW + 150)
ok("derives switches", payload["category_switches"] == [], payload["category_switches"])
ok("sample_seconds passes through", payload["sample_seconds"] == 30)

# A recording with no start of its own must NOT borrow the tracked stream's:
# drawn against a run it was never part of, the elapsed axis reads nonsense.
s2 = store("borrow")
series("222", s2)  # no "s" on any point
own = S.history_payload(s2, "222", tracked="222", latest_start=NOW - 5000)
other = S.history_payload(s2, "222", tracked="999", latest_start=NOW - 5000)
ok("the tracked stream may borrow a start", own["started_at"] == NOW - 5000, own["started_at"])
ok("a past recording may not", other["started_at"] is None, other["started_at"])
ok("...and is not marked tracked", other["tracked"] is False)

# --- windowing ----------------------------------------------------------------

s3 = store("window")
series("333", s3, count=10)
ok("since trims the front", S.history_payload(s3, "333", since=NOW + 150)["count"] == 5,
   S.history_payload(s3, "333", since=NOW + 150)["count"])
ok("until trims the back", S.history_payload(s3, "333", until=NOW + 60)["count"] == 3,
   S.history_payload(s3, "333", until=NOW + 60)["count"])
ok("since and until together", S.history_payload(s3, "333", since=NOW + 60, until=NOW + 120)["count"] == 3)
ok("points=0 means no thinning", S.history_payload(s3, "333", points=0)["count"] == 10)
ok("an unknown stream is empty, not an error", S.history_payload(s3, "999")["count"] == 0)

# Sample limits must apply within the requested chunk, never to later data.
chunk_store = store("chunk")
for i in range(100):
    chunk_store.record("chunk", {"t": NOW + i * 30, "v": i})
chunk = S.history_payload(chunk_store, "chunk", since=NOW + 60, until=NOW + 150, points=4)
ok("earlier chunks retain their sample budget", chunk["count"] == 4, chunk)
ok("chunk boundaries survive thinning", [p["t"] for p in chunk["points"]] == [NOW + i * 30 for i in range(2, 6)])

# --- the browse list -----------------------------------------------------------

s4 = store("index")
series("444", s4, start=NOW - 60)
series("555", s4, count=4)
s4.note("444", {"title": "A stream", "channel": "Someone", "slug": "v444"})
index = S.history_index(s4, tracked="444", sample_seconds=30)
ok("lists every recording", index["count"] == 2, index["count"])
by_id = {row["video_id"]: row for row in index["streams"]}
ok("names the one it knows", by_id["444"]["title"] == "A stream", by_id["444"].get("title"))
ok("...and leaves the other unnamed", "title" not in by_id["555"], by_id["555"])
ok("marks which is tracked", by_id["444"]["tracked"] and not by_id["555"]["tracked"])
# ranks run 10, 8, 6 across the ranked samples, so the best is 6
ok("summarises without drawing", by_id["444"]["peak_viewers"] == 105 and by_id["444"]["best_rank"] == 6,
   [by_id["444"]["peak_viewers"], by_id["444"]["best_rank"]])
ok("counts the ranked samples", by_id["444"]["ranked_samples"] == 3, by_id["444"]["ranked_samples"])
ok("reports the run length", by_id["444"]["duration_seconds"] == 150.0, by_id["444"]["duration_seconds"])
ok("an empty store lists nothing", S.history_index(store("empty"))["count"] == 0)

# --- csv -----------------------------------------------------------------------

s5 = store("csv")
s5.record("666", {"t": NOW, "v": 40, "r": 41, "n": 664, "s": NOW - 600, "cr": {"gaming": 4}, "cp": "gaming"})
s5.record("666", {"t": NOW + 30, "v": 42, "c": 9, "e": 21.4, "m": 3.2})
s5.record("666", {"t": NOW + 60, "v": 44, "r": 38, "n": 664, "cr": {"gaming": 3, "sea-of-stars": 1}})
rows = list(csv.reader(io.StringIO(S.history_csv(s5.series("666")))))
header, body = rows[0], rows[1:]
ok("a row per sample", len(body) == 3, len(body))
ok("fixed columns first", header[:5] == ["t", "iso", "elapsed_seconds", "viewers", "rank"], header[:5])
ok("a column per category seen", header[-2:] == ["rank:gaming", "rank:sea-of-stars"], header[-2:])
ok("elapsed counts from the stream start", body[0][2] == "600.0", body[0][2])
ok("un-measured cells are blank, not zero", body[1][header.index("rank")] == "", body[1])
ok("a category absent from a sample is blank",
   body[0][header.index("rank:sea-of-stars")] == "", body[0])
ok("...and present where it was measured",
   body[2][header.index("rank:sea-of-stars")] == "1", body[2])
ok("iso is readable", body[0][1].startswith("20"), body[0][1])
ok("an empty series still yields a header", len(list(csv.reader(io.StringIO(S.history_csv([]))))) == 1)

# --- ids that are not ids -------------------------------------------------------

s6 = store("safety")
series("777", s6)
for probe in ("../../../../etc/passwd", "a/b", "..", "x" * 80, ""):
    ok(f"refuses {probe!r:24}", S.history_payload(s6, probe)["count"] == 0)
ok("...and refuses to store under one", s6.record("../evil", {"v": 1}) is None)
ok("...and its metadata", s6.note("../evil", {"title": "no"}) == {})
ok("nothing escaped the directory", sorted(p.name for p in (TMP / "safety").iterdir()) == ["777.jsonl"],
   sorted(p.name for p in (TMP / "safety").iterdir()))

upcoming_store = store("upcoming-state")
upcoming_store.record("888", {"t":NOW, "v":8,"st":1})
upcoming_store.record("888", {"t":NOW+30,"v":9})
upcoming = S.history_index(upcoming_store, tracked="888", recording={"888":{"waiting":True}})["streams"][0]
ok("recording and broadcasting are distinct API facts", upcoming["recording"] and upcoming["waiting"] and upcoming["livestream_status"]==1)
ok("timeline API preserves upcoming state through unknown samples", S.history_payload(upcoming_store, "888")["livestream_status"]==1)

print()
print("FAILED" if FAILURES else "all passed")
sys.exit(1 if FAILURES else 0)
