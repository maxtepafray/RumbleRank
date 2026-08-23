#!/usr/bin/env python3
"""The weather over Rumble: how much is live, and who is watching it.

Every recording cycle already walks the whole live catalog to work out where
one stream sits in it. That walk describes the entire field — how many streams
are live, how many people are watching, how lopsidedly that audience is spread —
and throwing it away to keep one rank was wasteful. So each walk also writes a
climate point, and the same store, retention and thinning that serve a stream's
timeline serve this one.

It is a series like any other, kept under its own directory so it is never
mistaken for a recording of a stream.
"""

from __future__ import annotations

from pathlib import Path

from rumble_rank.history import HistoryStore

#: One series, always. The key is a name rather than a video id.
KEY = "global"


class ClimateStore(HistoryStore):
    """Timeline of the field as a whole rather than of one stream."""

    #: n live streams, v total viewers, md median, p9 90th percentile, mx the
    #: biggest, av the mean, w how many have any audience at all, b the
    #: distribution across size buckets.
    POINT_FIELDS = ("n", "v", "md", "p9", "mx", "av", "w", "b")

    def record_climate(self, point: dict) -> dict | None:
        return self.record(KEY, point)

    def series_climate(self, **kwargs) -> list[dict]:
        return self.series(KEY, **kwargs)


def default_dir(history_dir: Path | None = None) -> Path:
    """Beside the recordings, not among them."""
    if history_dir:
        return Path(history_dir).parent / "climate"
    from rumble_rank.history import default_dir as history_default

    return history_default().parent / "climate"
