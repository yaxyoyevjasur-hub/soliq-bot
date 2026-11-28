"""Bepul muqova rasm: sarlavha yozilgan brendli rasm (Gemini rasm kvotasi bo'lmasa ishlatiladi)."""
import re
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

W, H = 1280, 720
FONT_BOLD = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
]
FONT_REG = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
]


def _font(paths, size):
    for p in paths:
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _clean(title: str) -> str:
    title = re.sub(r"<[^>]+>", "", title)
    # emoji va maxsus belgilarni olib tashlaymiz (shriftda yo'q)
    title = "".join(ch for ch in title if ch.isalnum() or ch in " .,:;!?%-–—«»\"'()/№+")
    return " ".join(title.split())


def _wrap(draw, text, font, max_w):
    lines, cur = [], ""
    for word in text.split():
        test = f"{cur} {word}".strip()
        if draw.textlength(test, font=font) <= max_w:
            cur = test
        else:
            if cur:
                lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def make_cover(title: str, path: str, brand: str = "СОЛИҚ МАСЛАҲАТИ",
               handle: str = "@Jasur_Gayratovich_Soliqmaslahati") -> Optional[str]:
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)
    # to'q ko'k -> yashil gradient
    top, bottom = (12, 44, 92), (14, 110, 96)
    for y in range(H):
        t = y / H
        d.line([(0, y), (W, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(top, bottom)))
    # dekor: oltin chiziq va doiralar
    d.ellipse([W - 360, -200, W + 160, 320], outline=(255, 255, 255, 40), width=3)
    d.ellipse([W - 260, H - 220, W + 60, H + 100], outline=(255, 255, 255), width=2)
    d.rectangle([80, 110, 200, 118], fill=(242, 184, 48))

    d.text((80, 60), brand, font=_font(FONT_BOLD, 34), fill=(242, 184, 48))

    text = _clean(title) or "Солиқ янгилиги"
    size = 64
    while size >= 36:
        f = _font(FONT_BOLD, size)
        lines = _wrap(d, text, f, W - 220)
        if len(lines) <= 5:
            break
        size -= 4
    lines = lines[:6]
    lh = int(size * 1.25)
    y = 160 + max(0, (H - 300 - lh * len(lines)) // 2)
    for line in lines:
        d.text((80, y), line, font=f, fill=(255, 255, 255))
        y += lh

    d.text((80, H - 80), handle, font=_font(FONT_REG, 28), fill=(220, 232, 240))
    img.save(path, "PNG")
    return path
