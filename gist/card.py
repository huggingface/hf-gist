"""Generate a compact, revision-specific Open Graph card locally."""

from functools import lru_cache
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont


@lru_cache(maxsize=128)
def social_card(title, author, revision):
    paper = "#fffcf6"
    ink = "#202431"
    yellow = "#ffd34d"
    image = Image.new("RGB", (1200, 630), paper)
    draw = ImageDraw.Draw(image)

    def font(px):
        return ImageFont.truetype("DejaVuSans-Bold.ttf", px)

    draw.rounded_rectangle((66, 62, 132, 128), 14, fill=yellow)
    for i, width in enumerate((34, 34, 21)):
        draw.rounded_rectangle((82, 79 + 13 * i, 82 + width, 84 + 13 * i), 2, fill=ink)
    draw.text((152, 67), "hf-gist", font=font(40), fill=ink)
    for i, h in enumerate((60, 110, 85, 180, 140, 235)):
        x = 815 + i * 55
        draw.rounded_rectangle(
            (x, 558 - h, x + 39, 558), 8, fill=yellow if i == 5 else "#efe6d3"
        )
    title = " ".join(title.split())
    for px in (72, 64, 54, 46):
        face = font(px)
        lines = []
        line = ""
        for char in title:
            if draw.textlength(line + char, font=face) > 860:
                before, space, after = line.rpartition(" ")
                if space and len(before) > len(line) * 0.6:
                    lines.append(before)
                    line = after
                else:
                    lines.append(line)
                    line = ""
            line += char
        lines.append(line.strip())
        if len(lines) * px <= 258 and len(lines) <= 4:
            break
    if len(lines) > 4:
        lines[3] = lines[3][:-2] + "…"
    for i, line in enumerate(lines[:4]):
        draw.text((66, 164 + i * int(px * 1.15)), line.strip(), font=face, fill=ink)
    draw.text(
        (70, 516), f"@{author}  ·  Revision {revision}", font=font(30), fill="#555966"
    )
    out = BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()
