#!/usr/bin/env python3
"""Remove the blue-grey studio background from the profile icon baseline.

The 24-bit BMP input is produced from the PNG baseline with macOS `sips`.
The flood fill follows the smooth background field from the image border and
stops at dark contours, preserving the headphones even where their shaded
blue-grey pixels are close to the room color.
"""

from __future__ import annotations

import struct
import sys
import zlib
from collections import deque
from pathlib import Path


def read_bmp(path: Path) -> tuple[int, int, list[tuple[int, int, int]]]:
    data = path.read_bytes()
    if data[:2] != b"BM":
        raise ValueError("input must be a 24-bit BMP")

    pixel_offset = struct.unpack_from("<I", data, 10)[0]
    width, raw_height = struct.unpack_from("<ii", data, 18)
    bpp = struct.unpack_from("<H", data, 28)[0]
    if bpp != 24:
        raise ValueError(f"unsupported BMP depth: {bpp}")

    height = abs(raw_height)
    stride = ((width * 24 + 31) // 32) * 4
    pixels: list[tuple[int, int, int]] = []

    for y in range(height):
        row = y if raw_height < 0 else height - 1 - y
        start = pixel_offset + row * stride
        for x in range(width):
            i = start + x * 3
            b, g, r = data[i], data[i + 1], data[i + 2]
            pixels.append((r, g, b))
    return width, height, pixels


def is_background(pixel: tuple[int, int, int]) -> bool:
    r, g, b = pixel
    return (
        40 <= r <= 122
        and 68 <= g <= 154
        and 98 <= b <= 186
        and b - r >= 38
        and g - r >= 18
        and b >= g
    )


def build_foreground_mask(
    width: int, height: int, pixels: list[tuple[int, int, int]]
) -> list[bool]:
    background = bytearray(width * height)
    queue: deque[int] = deque()

    def queue_seed(index: int) -> None:
        if not background[index] and is_background(pixels[index]):
            background[index] = 1
            queue.append(index)

    for x in range(width):
        queue_seed(x)
        queue_seed((height - 1) * width + x)
    for y in range(height):
        queue_seed(y * width)
        queue_seed(y * width + width - 1)

    while queue:
        index = queue.popleft()
        x = index % width
        y = index // width

        if x > 0:
            queue_seed(index - 1)
        if x + 1 < width:
            queue_seed(index + 1)
        if y > 0:
            queue_seed(index - width)
        if y + 1 < height:
            queue_seed(index + width)

    return [not flag for flag in background]


def remove_lower_clothing(
    width: int,
    height: int,
    pixels: list[tuple[int, int, int]],
    mask: list[bool],
) -> list[bool]:
    """Drop the blue-grey jacket remnants below the neck.

    Warm skin and golden hair remain; cool-toned clothing pixels connected to
    the lower crop are removed so the icon ends on a clean freeform bust.
    """
    cleaned = list(mask)
    for y in range(132, height):
        row = y * width
        for x in range(width):
            index = row + x
            if not cleaned[index]:
                continue
            r, g, b = pixels[index]
            cool_clothing = b >= r - 5
            if cool_clothing:
                cleaned[index] = False
    return cleaned


def remove_left_background_pockets(
    width: int,
    height: int,
    pixels: list[tuple[int, int, int]],
    mask: list[bool],
) -> list[bool]:
    """Clear tiny trapped background patches between the front hair tufts."""
    cleaned = list(mask)
    for y in range(min(115, height)):
        row = y * width
        for x in range(min(56, width)):
            index = row + x
            if cleaned[index] and is_background(pixels[index]):
                cleaned[index] = False
    return cleaned


def blur_alpha(mask: list[bool], width: int, height: int) -> list[int]:
    source = [255 if value else 0 for value in mask]
    horizontal = [0] * (width * height)
    result = [0] * (width * height)
    kernel = (1, 2, 1)

    for y in range(height):
        row = y * width
        for x in range(width):
            left = source[row + max(0, x - 1)]
            center = source[row + x]
            right = source[row + min(width - 1, x + 1)]
            horizontal[row + x] = (
                left * kernel[0] + center * kernel[1] + right * kernel[2]
            ) // 4

    for y in range(height):
        for x in range(width):
            above = horizontal[max(0, y - 1) * width + x]
            center = horizontal[y * width + x]
            below = horizontal[min(height - 1, y + 1) * width + x]
            result[y * width + x] = (
                above * kernel[0] + center * kernel[1] + below * kernel[2]
            ) // 4
    return result


def decontaminate_edge_colors(
    width: int,
    height: int,
    pixels: list[tuple[int, int, int]],
    mask: list[bool],
    alpha: list[int],
) -> list[tuple[int, int, int]]:
    """Replace blue-background fringe RGB with nearby interior subject color."""
    output = list(pixels)
    for y in range(height):
        for x in range(width):
            index = y * width + x
            if alpha[index] <= 2:
                output[index] = (0, 0, 0)
                continue
            if alpha[index] >= 250:
                continue

            samples: list[tuple[int, int, int]] = []
            for dy in range(-2, 3):
                yy = y + dy
                if yy < 0 or yy >= height:
                    continue
                for dx in range(-2, 3):
                    xx = x + dx
                    if xx < 0 or xx >= width:
                        continue
                    neighbor = yy * width + xx
                    if mask[neighbor] and alpha[neighbor] >= 230:
                        samples.append(pixels[neighbor])

            if samples:
                count = len(samples)
                output[index] = (
                    sum(p[0] for p in samples) // count,
                    sum(p[1] for p in samples) // count,
                    sum(p[2] for p in samples) // count,
                )
    return output


def write_rgba_png(
    path: Path,
    width: int,
    height: int,
    pixels: list[tuple[int, int, int]],
    alpha: list[int],
) -> None:
    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
        )

    rows = bytearray()
    for y in range(height):
        rows.append(0)
        row = y * width
        for x in range(width):
            r, g, b = pixels[row + x]
            rows.extend((r, g, b, alpha[row + x]))

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes(rows), level=9))
        + chunk(b"IEND", b"")
    )
    path.write_bytes(png)


def crop_to_foreground(
    width: int,
    height: int,
    pixels: list[tuple[int, int, int]],
    alpha: list[int],
    padding: int = 2,
) -> tuple[int, int, list[tuple[int, int, int]], list[int]]:
    xs: list[int] = []
    ys: list[int] = []

    for y in range(height):
        for x in range(width):
            if alpha[y * width + x] > 8:
                xs.append(x)
                ys.append(y)

    if not xs:
        raise ValueError("foreground mask is empty")

    min_x = max(0, min(xs) - padding)
    max_x = min(width - 1, max(xs) + padding)
    min_y = max(0, min(ys) - padding)
    max_y = min(height - 1, max(ys) + padding)
    out_width = max_x - min_x + 1
    out_height = max_y - min_y + 1

    out_pixels: list[tuple[int, int, int]] = []
    out_alpha: list[int] = []
    for y in range(min_y, max_y + 1):
        start = y * width
        for x in range(min_x, max_x + 1):
            index = start + x
            out_pixels.append(pixels[index])
            out_alpha.append(alpha[index])
    return out_width, out_height, out_pixels, out_alpha


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: cutout_profile.py <input.bmp> <output.png>", file=sys.stderr)
        return 2

    input_path = Path(sys.argv[1])
    output_path = Path(sys.argv[2])
    width, height, pixels = read_bmp(input_path)
    mask = build_foreground_mask(width, height, pixels)
    mask = remove_lower_clothing(width, height, pixels, mask)
    mask = remove_left_background_pockets(width, height, pixels, mask)
    alpha = blur_alpha(mask, width, height)
    pixels = decontaminate_edge_colors(width, height, pixels, mask, alpha)
    width, height, pixels, alpha = crop_to_foreground(
        width, height, pixels, alpha
    )
    write_rgba_png(output_path, width, height, pixels, alpha)
    print(f"{output_path} {width}x{height} RGBA")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
