from __future__ import annotations

import base64
import binascii
import hashlib
import re
from collections import OrderedDict
from io import BytesIO
from threading import Lock

from PIL import Image, ImageOps, UnidentifiedImageError

DATA_IMAGE = re.compile(r"data:image/(?:png|jpeg|webp);base64,([A-Za-z0-9+/=]+)", re.ASCII)
THUMBNAIL_SIDE = 480
MAX_ARTWORK_BYTES = 8 * 1024 * 1024
MAX_ARTWORK_PIXELS = 16_000_000

_thumbnails: OrderedDict[str, bytes] = OrderedDict()
_thumbnail_lock = Lock()


def embedded_artwork(data: str | None) -> bytes | None:
    if not isinstance(data, str) or len(data) > (MAX_ARTWORK_BYTES * 4 // 3) + 64:
        return None
    match = DATA_IMAGE.fullmatch(data)
    if match is None:
        return None
    try:
        return base64.b64decode(match[1], validate=True)
    except (ValueError, binascii.Error):
        return None


def thumbnail_version(artwork: bytes) -> str:
    digest = hashlib.sha256(b"puzzary-library-webp-v1\0")
    digest.update(artwork)
    return digest.hexdigest()


def thumbnail(artwork: bytes, version: str) -> bytes | None:
    with _thumbnail_lock:
        cached = _thumbnails.get(version)
        if cached is not None:
            _thumbnails.move_to_end(version)
            return cached
    if not 0 < len(artwork) <= MAX_ARTWORK_BYTES:
        return None
    try:
        with Image.open(BytesIO(artwork), formats=("PNG", "JPEG", "WEBP")) as source:
            if source.width * source.height > MAX_ARTWORK_PIXELS:
                return None
            upright = ImageOps.exif_transpose(source)
            upright.thumbnail((THUMBNAIL_SIDE, THUMBNAIL_SIDE), Image.Resampling.LANCZOS)
            output = BytesIO()
            # Create fresh pixels so no source metadata is kept.
            resized = Image.new("RGBA", upright.size)
            resized.paste(upright.convert("RGBA"))
            resized.save(output, "WEBP", quality=87)
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError):
        return None
    data = output.getvalue()
    if len(data) <= 128 * 1024:
        with _thumbnail_lock:
            _thumbnails[version] = data
            _thumbnails.move_to_end(version)
            if len(_thumbnails) > 96:
                _thumbnails.popitem(last=False)
    return data
