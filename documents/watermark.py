"""
Render documents as page images for the in-app viewer.

Confidential documents are never sent to the browser as the original file:
each PDF page (or the image) is rendered on the server and stamped with a
diagonal "CONFIDENTIAL" watermark, tiled across the page with the viewer's
name and the time, plus a footer band. A leaked screenshot shows who opened it.
"""
import io
import math
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

RED = (200, 30, 60)
MAX_WIDTH = 1400  # pixels; enough to read small print, small enough to load quickly


@lru_cache(maxsize=16)
def _font(size, bold=True):
    names = (["arialbd.ttf", "DejaVuSans-Bold.ttf", "Arial Bold.ttf"] if bold
             else ["arial.ttf", "DejaVuSans.ttf", "Arial.ttf"])
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # very old Pillow
        return ImageFont.load_default()


def _text_size(draw, text, font):
    left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
    return right - left, bottom - top


def stamp(image, viewer_line, confidential=True):
    """Return a copy of a PIL image with the watermark (confidential) and viewer footer drawn on it."""
    base = image.convert("RGBA")
    w, h = base.size
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))

    if confidential:
        # One big diagonal word across the middle…
        big = _font(max(28, int(min(w, h) / 7)))
        tile = Image.new("RGBA", (int(math.hypot(w, h)), int(math.hypot(w, h))), (0, 0, 0, 0))
        td = ImageDraw.Draw(tile)
        tw, th = _text_size(td, "CONFIDENTIAL", big)
        td.text(((tile.width - tw) / 2, (tile.height - th) / 2), "CONFIDENTIAL", font=big, fill=RED + (58,))
        # …and a repeated small line with the viewer's name, so every part of the page is marked.
        small = _font(max(11, int(w / 70)), bold=False)
        line = f"CONFIDENTIAL · {viewer_line}"
        sw, sh = _text_size(td, line, small)
        step_x, step_y = sw + max(60, sw // 3), max(sh * 7, 90)
        for row, y in enumerate(range(0, tile.height, step_y)):
            offset = (row % 2) * (step_x // 2)
            for x in range(-step_x + offset, tile.width, step_x):
                td.text((x, y), line, font=small, fill=RED + (34,))
        angle = math.degrees(math.atan2(h, w))
        tile = tile.rotate(angle, resample=Image.BICUBIC)
        overlay.alpha_composite(tile, ((w - tile.width) // 2, (h - tile.height) // 2))

    # Footer band: who opened it and when.
    od = ImageDraw.Draw(overlay)
    foot = _font(max(11, int(w / 90)), bold=confidential)
    text = (f"CONFIDENTIAL — {viewer_line}" if confidential else viewer_line)
    fw, fh = _text_size(od, text, foot)
    band = fh + 14
    od.rectangle([0, h - band, w, h], fill=(RED + (215,)) if confidential else (15, 23, 42, 150))
    od.text(((w - fw) / 2, h - band + 6), text, font=foot, fill=(255, 255, 255, 255))

    return Image.alpha_composite(base, overlay).convert("RGB")


def _to_bytes(image):
    out = io.BytesIO()
    image.save(out, "JPEG", quality=82, optimize=True)
    return out.getvalue()


def pdf_page_count(path):
    import pymupdf
    with pymupdf.open(path) as pdf:
        return pdf.page_count


def render_pdf_page(path, index, viewer_line, confidential=True):
    """One PDF page as a watermarked JPEG."""
    import pymupdf
    with pymupdf.open(path) as pdf:
        if not 0 <= index < pdf.page_count:
            raise IndexError(index)
        page = pdf[index]
        zoom = min(2.0, MAX_WIDTH / max(page.rect.width, 1))
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    return _to_bytes(stamp(image, viewer_line, confidential))


def render_image(path, viewer_line, confidential=True):
    with Image.open(path) as img:
        img.load()
        image = img.convert("RGB")
    if image.width > MAX_WIDTH:
        image = image.resize((MAX_WIDTH, int(image.height * MAX_WIDTH / image.width)), Image.LANCZOS)
    return _to_bytes(stamp(image, viewer_line, confidential))
