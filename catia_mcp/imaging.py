"""Minimal image helpers without third-party packages (BMP -> PNG)."""

from __future__ import annotations

import struct
import zlib


def bmp_size(data: bytes) -> tuple[int, int]:
    if data[:2] != b"BM":
        raise ValueError("not a BMP file")
    width, height = struct.unpack_from("<ii", data, 18)
    return width, abs(height)


def bmp_to_png(data: bytes, max_side: int | None = None) -> bytes:
    """Convert an uncompressed 24- or 32-bit BMP (as CATIA writes) to PNG.

    With max_side, every k-th pixel is kept (k the smallest integer that
    brings the longer side to max_side or below): no resampling library.
    """
    if data[:2] != b"BM":
        raise ValueError("not a BMP file")
    offset = struct.unpack_from("<I", data, 10)[0]
    header_size = struct.unpack_from("<I", data, 14)[0]
    width, height = struct.unpack_from("<ii", data, 18)
    bits = struct.unpack_from("<H", data, 28)[0]
    compression = struct.unpack_from("<I", data, 30)[0] if header_size >= 40 else 0
    if bits not in (24, 32) or compression not in (0, 3):
        raise ValueError(f"unsupported BMP: {bits} bit, compression {compression}")
    bottom_up = height > 0
    height = abs(height)
    step = bits // 8
    stride = (width * step + 3) & ~3
    k = 1
    if max_side and max(width, height) > max_side:
        k = -(-max(width, height) // max_side)
    rows = []
    for y in range(0, height, k):
        source_row = height - 1 - y if bottom_up else y
        start = offset + source_row * stride
        row = data[start : start + width * step]
        rgb = bytearray(width * 3)
        rgb[0::3] = row[2::step]
        rgb[1::3] = row[1::step]
        rgb[2::3] = row[0::step]
        if k > 1:
            pixels = [rgb[i : i + 3] for i in range(0, len(rgb), 3 * k)]
            rgb = bytearray(b"".join(pixels))
        rows.append(b"\x00" + bytes(rgb))
    raw = b"".join(rows)
    if k > 1:
        width = -(-width // k)
        height = len(rows)

    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body))
            + kind
            + body
            + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )
