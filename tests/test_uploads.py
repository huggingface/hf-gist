from io import BytesIO

import pytest
from fastapi import HTTPException
from PIL import ExifTags, Image

from gist.images import validate_image


def test_public_image_policy():
    out = BytesIO()
    Image.new("1", (5500, 4800)).save(out, "PNG")
    with pytest.raises(HTTPException, match="megapixels"):
        validate_image(out.getvalue(), "image/png", "chart.png")
    out = BytesIO()
    photo = Image.new("RGB", (25, 25))
    tags = photo.getexif()
    tags[ExifTags.IFD.GPSInfo] = {1: "N"}
    photo.save(out, "JPEG", exif=tags)
    with pytest.raises(HTTPException, match="location metadata"):
        validate_image(out.getvalue(), "image/jpeg", "photo.jpg")
