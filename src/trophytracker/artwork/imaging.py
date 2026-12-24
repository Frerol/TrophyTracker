"""Safe image validation, PNG encoding and square RGBA conversion."""
from __future__ import annotations

import io
from pathlib import Path
import warnings

from PIL import Image

from .models import ArtworkImage

MAX_IMAGE_PIXELS = 16_000_000


class ImageError(Exception):
    """Raised when image data is unreadable, malformed or too large."""


def _load(source: bytes | Path) -> Image.Image:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            if isinstance(source, (bytes, bytearray, memoryview)):
                image = Image.open(io.BytesIO(bytes(source)))
            else:
                image = Image.open(source)
    except Exception:
        raise ImageError("The file could not be read as an image.") from None
    try:
        width, height = image.size
        if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
            raise ImageError("The image dimensions are not supported.")
        image.load()
        return image
    except ImageError:
        image.close()
        raise
    except Exception:
        image.close()
        raise ImageError("The file could not be read as an image.") from None


def validate_image(source: bytes | Path) -> tuple[int, int]:
    """Validate an image, enforcing the shared pixel budget."""
    image = _load(source)
    try:
        return image.size
    finally:
        image.close()


def decode_square(source: bytes | Path, size: int) -> ArtworkImage:
    """Decode, center-crop and resize an image to a square RGBA bitmap."""
    if size <= 0:
        raise ImageError("The image size is not supported.")
    image = _load(source)
    try:
        rgba = image.convert("RGBA")
        try:
            width, height = rgba.size
            side = min(width, height)
            left = (width - side) // 2
            top = (height - side) // 2
            if side != width or side != height:
                rgba = rgba.crop((left, top, left + side, top + side))
            if side != size:
                rgba = rgba.resize((size, size), Image.Resampling.LANCZOS)
            data = rgba.tobytes("raw", "RGBA")
            if len(data) != size * size * 4:
                raise ImageError("The image dimensions are not supported.")
            return ArtworkImage(size, size, data)
        finally:
            rgba.close()
    except ImageError:
        raise
    except Exception:
        raise ImageError("The file could not be read as an image.") from None
    finally:
        image.close()


def encode_png(source: bytes | Path) -> bytes:
    """Validate an image and re-encode its first frame as PNG."""
    image = _load(source)
    try:
        try:
            rgba = image.convert("RGBA")
            try:
                output = io.BytesIO()
                rgba.save(output, format="PNG")
                return output.getvalue()
            finally:
                rgba.close()
        except Exception:
            raise ImageError("The file could not be read as an image.") from None
    finally:
        image.close()
