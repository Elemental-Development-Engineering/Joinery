"""Bounded single-frame image normalization. Never persist uploaded bytes."""

import io
import threading
from collections.abc import Iterable

from PIL import Image, ImageOps, UnidentifiedImageError

from joinery.assets import MAX_BLOB

MAX_UPLOAD = 15 * 1024**2
MAX_PIXELS = 40_000_000
_slots = threading.BoundedSemaphore(2)


def normalize(chunks: Iterable[bytes], *, allow_heic: bool = False) -> dict[str, bytes]:
    data = io.BytesIO()
    for chunk in chunks:
        if data.tell() + len(chunk) > MAX_UPLOAD:
            raise ValueError("Oversized upload")
        data.write(chunk)
    formats = ["JPEG", "PNG", "WEBP"]
    if allow_heic:
        from importlib import import_module

        import_module("pi_heif").register_heif_opener()
        formats.append("HEIF")
    with _slots:
        try:
            with Image.open(data, formats=formats) as src:
                if src.width * src.height > MAX_PIXELS or getattr(src, "is_animated", False):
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
