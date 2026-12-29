"""Bounded single-frame image normalization. Never persist uploaded bytes."""

import io
import threading
from collections.abc import Iterable

from PIL import Image, ImageOps, UnidentifiedImageError

from joinery.assets import MAX_BLOB

MAX_UPLOAD = 15 * 1024**2
MAX_EDGE = 16383  # WebP encoder limit
MAX_PIXELS = 40_000_000
_slots = threading.BoundedSemaphore(2)


def _check_webp(header: bytes) -> None:
    """Bound the RIFF canvas before Pillow constructs WebPAnimDecoder."""
    if not header.startswith(b"RIFF") or header[8:12] != b"WEBP":
        return
    chunk = header[12:16]
    if chunk == b"VP8X" and len(header) >= 30:
        width = 1 + int.from_bytes(header[24:27], "little")
        height = 1 + int.from_bytes(header[27:30], "little")
    elif chunk == b"VP8L" and len(header) >= 25 and header[20] == 0x2F:
        packed = int.from_bytes(header[21:25], "little")
        width = 1 + (packed & 0x3FFF)
        height = 1 + ((packed >> 14) & 0x3FFF)
    elif chunk == b"VP8 " and len(header) >= 30 and header[23:26] == b"\x9d\x01\x2a":
        width = int.from_bytes(header[26:28], "little") & 0x3FFF
        height = int.from_bytes(header[28:30], "little") & 0x3FFF
    else:
        raise ValueError("Invalid WebP header")
    if max(width, height) > MAX_EDGE or not 0 < width * height <= MAX_PIXELS:
        raise ValueError("Unsupported dimensions")


def normalize(chunks: Iterable[bytes], *, allow_heic: bool = False) -> dict[str, bytes]:
    with _slots:
        data = io.BytesIO()
        for chunk in chunks:
            if data.tell() + len(chunk) > MAX_UPLOAD:
                raise ValueError("Oversized upload")
            data.write(chunk)
        _check_webp(data.getvalue()[:30])
        formats = ["JPEG", "PNG", "WEBP"]
        if allow_heic:
            from importlib import import_module

            import_module("pi_heif").register_heif_opener()
            formats.append("HEIF")
        try:
            with Image.open(data, formats=formats) as src:
                if (
                    max(src.size) > MAX_EDGE
                    or src.width * src.height > MAX_PIXELS
                    or getattr(src, "is_animated", False)
                ):
                    raise ValueError("Unsupported dimensions or animation")
                master = ImageOps.exif_transpose(src).convert("RGBA")
                master.info.clear()
                variants = {}
                for name, width in (("master", None), ("small-v1", 320), ("large-v1", 1200)):
                    image = master
                    if width:
                        image = master.copy()
                        image.thumbnail((width, width), Image.Resampling.LANCZOS)
                    out = io.BytesIO()
                    image.save(out, format="WEBP", quality=90)
                    if out.tell() > MAX_BLOB:
                        raise ValueError("Encoded image too large")
                    variants[name] = out.getvalue()
                return variants
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError, SyntaxError) as exc:
            raise ValueError("Invalid image") from exc
