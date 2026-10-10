#!/usr/bin/env python3
"""Package the existing PNG icons into a Windows ICO container (no resizing)."""
from pathlib import Path
import struct
import sys

root = Path(__file__).resolve().parent.parent
sizes = (16, 32, 48, 256)
images = [(size, (root / f"rumble_rank/web/icons/icon-{size}.png").read_bytes()) for size in sizes]
offset = 6 + 16 * len(images)
entries = []
for size, data in images:
    entries.append(struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset))
    offset += len(data)
Path(sys.argv[1]).write_bytes(struct.pack("<HHH", 0, 1, len(images)) + b"".join(entries) + b"".join(data for _, data in images))
