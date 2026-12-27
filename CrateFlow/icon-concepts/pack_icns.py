#!/usr/bin/env python3
"""Pack a standard .iconset directory into a PNG-based macOS .icns file."""

from __future__ import annotations

import struct
import sys
from pathlib import Path


ICON_ENTRIES = [
    ("icp4", "icon_16x16.png"),
    ("ic11", "icon_16x16@2x.png"),
    ("icp5", "icon_32x32.png"),
    ("ic12", "icon_32x32@2x.png"),
    ("ic07", "icon_128x128.png"),
    ("ic13", "icon_128x128@2x.png"),
    ("ic08", "icon_256x256.png"),
    ("ic14", "icon_256x256@2x.png"),
    ("ic09", "icon_512x512.png"),
    ("ic10", "icon_512x512@2x.png"),
]


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: pack_icns.py <input.iconset> <output.icns>", file=sys.stderr)
        return 2

    source = Path(sys.argv[1])
    output = Path(sys.argv[2])
    chunks: list[bytes] = []

    for icon_type, filename in ICON_ENTRIES:
        payload = (source / filename).read_bytes()
        if payload[:8] != b"\x89PNG\r\n\x1a\n":
            raise ValueError(f"{filename} is not a PNG file")
        chunks.append(
            icon_type.encode("ascii")
            + struct.pack(">I", len(payload) + 8)
            + payload
        )

    body = b"".join(chunks)
    output.write_bytes(b"icns" + struct.pack(">I", len(body) + 8) + body)
    print(f"{output} {output.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
