"""Takes the screenshots that CI posts to pull requests, into the screenshots directory.

A placeholder that takes no real screenshot yet: it saves one blank image, so
that CI's screenshots job has a PNG to upload. Replace it with code that starts
the app and saves PNG files of it with Playwright (the screenshots dependency
group). CI gives the commit that the screenshots are of in SCREENSHOTS_COMMIT_ID.
"""

import os
import struct
import sys
import zlib
from pathlib import Path

DIRECTORY = Path("screenshots")


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def blank_png(width: int, height: int) -> bytes:
    """A white PNG image of that size."""
    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    rows = b"".join(b"\x00" + b"\xff" * width for _ in range(height))
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", header) + _chunk(b"IDAT", zlib.compress(rows)) + _chunk(b"IEND", b"")


def main() -> int:
    commit = os.environ.get("SCREENSHOTS_COMMIT_ID", "unknown")
    DIRECTORY.mkdir(exist_ok=True)
    (DIRECTORY / "placeholder.png").write_bytes(blank_png(320, 200))
    print(f"Saved a placeholder screenshot (commit {commit}).", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
