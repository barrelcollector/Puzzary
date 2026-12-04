from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps


CARD_SIZE = (1200, 630)
BRAND_MARK = Path(__file__).parent / "static" / "brand" / "puzzary-512.png"
PREVIEW_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SocialPreview:
    title: str
    description: str
    url: str
    artwork: bytes | None = None

    @property
    def image(self) -> str:
        metadata = json.dumps([self.title, self.description], ensure_ascii=False).encode()
        version = hashlib.sha256(b"puzzary-card-v1\0" + metadata + (self.artwork or b"")).hexdigest()[:16]
        return f"{self.url}/card.png?v={version}"


def puzzle_artwork(callback, play_payload: dict) -> bytes | None:
    if callback is None:
        return None
    try:
        artwork = callback(play_payload)
        if not isinstance(artwork, bytes) or not 0 < len(artwork) <= 5 * 1024 * 1024:
            return None
        with Image.open(BytesIO(artwork), formats=["PNG", "JPEG", "WEBP"]) as source:
            if source.width * source.height > 4_000_000:
                return None
            image = ImageOps.contain(source.convert("RGBA"), (420, 498))
        output = BytesIO()
        image.save(output, "PNG")
        return output.getvalue()
    except Exception:
        logger.warning("Module social preview artwork could not be rendered")
        return None


def draw_title(draw: ImageDraw.ImageDraw, title: str, left: int, right: int) -> None:
    font = ImageFont.load_default(size=66)
    remaining = " ".join(title.split())
    width = right - left
    for index in range(3):
        if draw.textlength(remaining, font=font) <= width:
            draw.text((left, 184 + index * 80), remaining, font=font, fill="white")
            return
        size = len(remaining)
        suffix = "…" if index == 2 else ""
        while draw.textlength(remaining[:size] + suffix, font=font) > width:
            size -= 1
        if index < 2 and " " in remaining[:size]:
            size = remaining.rfind(" ", 0, size)
        draw.text((left, 184 + index * 80), remaining[:size] + suffix, font=font, fill="white")
        remaining = remaining[size:].lstrip()


def render_card(preview: SocialPreview) -> bytes:
    image = Image.new("RGB", CARD_SIZE, "#101b18")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 1199, 11), fill="#66cdb9")
    draw.text((65, 79), "Puzzary", font=ImageFont.load_default(size=34), fill="#86dfce")
    with Image.open(BytesIO(preview.artwork) if preview.artwork else BRAND_MARK) as source:
        artwork = ImageOps.contain(source.convert("RGBA"), (420, 498) if preview.artwork else (324, 324))
    image.paste(artwork, (928 - artwork.width // 2, 315 - artwork.height // 2), artwork)
    draw_title(draw, preview.title, 65, 684)
    output = BytesIO()
    image.save(output, "PNG")
    return output.getvalue()
