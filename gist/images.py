"""Validate original uploads without changing pixels, compression, or animation."""

from io import BytesIO

from fastapi import HTTPException
from PIL import ExifTags, Image


def validate_image(raw: bytes, mime: str, name: str) -> None:
    fmt = mime.removeprefix("image/").upper()
    try:
        with Image.open(BytesIO(raw), formats=[fmt]) as image:
            if max(image.size) > 8192 or image.width * image.height > 25_000_000:
                raise HTTPException(
                    422,
                    f"{name}: resize to at most 25 megapixels and 8192 px per side.",
                )
            # Reading EXIF can consume PNG chunks, so verify first in its own stream.
            image.verify()
        with Image.open(BytesIO(raw), formats=[fmt]) as image:
            if ExifTags.IFD.GPSInfo in image.getexif():
                raise HTTPException(
                    422, f"{name}: remove location metadata before publishing."
                )
    except (OSError, SyntaxError, ValueError, EOFError, Image.DecompressionBombError):
        raise HTTPException(422, f"Invalid {mime} file: {name}.") from None
