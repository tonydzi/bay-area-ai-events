#!/usr/bin/env python3
"""Draw assets/icon.png (512x512 RGBA calendar glyph) with the Python standard library only.

What it does: paints a rounded calendar page (red header, two binder rings, a 4x3 grid of day cells with one
highlighted day) into a pixel buffer and writes it as a PNG through zlib (IHDR + IDAT + IEND chunks).
Why stdlib: the repo has no dependencies, and the icon must be reproducible by anyone with Python 3.9+.
Usage: python tools/make_icon.py [out.png]   (default: assets/icon.png next to this repo)
Does NOT: anti-alias, read fonts, or need Pillow.
"""
import os
import struct
import sys
import zlib

W = H = 512
BG = (0, 0, 0, 0)
PAGE = (255, 255, 255, 255)
HEADER = (220, 53, 69, 255)
RING = (60, 60, 70, 255)
CELL = (225, 229, 236, 255)
MARK = (13, 110, 253, 255)


def inside_round_rect(x, y, x0, y0, x1, y1, r):
    """True if pixel (x, y) is inside the rectangle [x0, x1) x [y0, y1) with corner radius r."""
    if not (x0 <= x < x1 and y0 <= y < y1):
        return False
    cx = min(max(x, x0 + r), x1 - 1 - r)
    cy = min(max(y, y0 + r), y1 - 1 - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def pixel(x, y):
    """Colour of one pixel of the glyph (layers from top to bottom)."""
    for rx in (176, 336):  # binder rings sit above the page edge
        if inside_round_rect(x, y, rx - 14, 40, rx + 14, 120, 14):
            return RING
    if not inside_round_rect(x, y, 48, 72, 464, 472, 48):
        return BG
    if y < 168:
        return HEADER
    for row in range(3):
        for col in range(4):
            x0, y0 = 88 + col * 88, 200 + row * 88
            if inside_round_rect(x, y, x0, y0, x0 + 72, y0 + 72, 12):
                return MARK if (row, col) == (1, 2) else CELL
    return PAGE


def png(width, height, rows):
    """Encode RGBA rows (lists of 4-tuples) as PNG bytes."""
    raw = b"".join(b"\x00" + bytes(c for px in r for c in px) for r in rows)  # filter type 0 per row

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)  # 8-bit RGBA
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "assets", "icon.png")
    with open(out, "wb") as f:
        f.write(png(W, H, [[pixel(x, y) for x in range(W)] for y in range(H)]))
    print(out)


if __name__ == "__main__":
    main()
