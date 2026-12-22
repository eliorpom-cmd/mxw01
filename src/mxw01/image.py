"""Turns pictures into the 1-bit rows the printer takes. Needs Pillow."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from .protocol import MAX_LINES, WIDTH_BYTES, WIDTH_PIXELS

if TYPE_CHECKING:
    from PIL import Image

# Pillow puts the leftmost pixel in the high bit, the printer wants it in the low bit.
_REVERSE_BITS = bytes(int(f"{byte:08b}"[::-1], 2) for byte in range(256))


def prepare_image(
    image: Image.Image | str | os.PathLike[str], *, dither: bool = True
) -> Image.Image:
    """Return the picture as it will look on paper: 384 pixels wide, black and white.

    A wider picture is scaled down. A narrower one keeps its exact pixels and is centered,
    so QR codes and pixel art stay sharp.
    """
    try:
        from PIL import Image, ImageOps
    except ImportError as err:
        raise ImportError('Printing images needs Pillow: pip install "mxw01[image]"') from err

    if isinstance(image, (str, os.PathLike)):
        with Image.open(image) as opened:
            opened.load()
            image = opened
    picture = ImageOps.exif_transpose(image)
    if picture.mode == "F":
        raise ValueError("floating point images are not supported, convert to 8 bits first")
    if picture.mode.startswith("I"):
        # 16-bit grayscale. Pillow would clip it to white instead of scaling it.
        picture = picture.convert("I").point(lambda value: value * (1 / 257)).convert("L")
    picture = picture.convert("RGBA")
    if picture.width > WIDTH_PIXELS:
        height = max(1, round(picture.height * WIDTH_PIXELS / picture.width))
        picture = picture.resize((WIDTH_PIXELS, height), Image.Resampling.LANCZOS)
    if not 0 < picture.height <= MAX_LINES:
        raise ValueError(f"image must be 1 to {MAX_LINES} lines tall, got {picture.height}")

    # Transparent areas are paper, not ink.
    page = Image.new("RGBA", (WIDTH_PIXELS, picture.height), "white")
    page.alpha_composite(picture, ((WIDTH_PIXELS - picture.width) // 2, 0))
    gray = page.convert("L")
    method = Image.Dither.FLOYDSTEINBERG if dither else Image.Dither.NONE
    return gray.convert("1", dither=method)


def image_to_lines(
    image: Image.Image | str | os.PathLike[str], *, dither: bool = True, rotate: bool = True
) -> list[bytes]:
    """Convert a picture to rows for `print_lines`, in the order the printer takes them.

    With `rotate` the bottom of the picture comes out first, so it reads the right way up
    once torn off.
    """
    page = prepare_image(image, dither=dither)
    from PIL import Image

    if rotate:
        page = page.transpose(Image.Transpose.ROTATE_180)
    # In Pillow 1 is white, on the wire 1 is black.
    data = bytes(byte ^ 0xFF for byte in page.tobytes()).translate(_REVERSE_BITS)
    return [data[at : at + WIDTH_BYTES] for at in range(0, len(data), WIDTH_BYTES)]
