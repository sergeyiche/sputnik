#!/usr/bin/env python3
"""Генерация аватара и обложки сообщества VK для «Спутника».

Запуск:  .venv/bin/python branding/vk/make_assets.py
Результат: branding/vk/avatar-400.png, cover-1590x400.png, avatar-400-badge.png

Палитра — branding/README.md. Шрифт — DejaVu Sans (Cyrillic, есть в системе).
Текст обложки держим в центральной зоне 1196×400: её видно в мобильном VK.
"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parents[2]
BRAND = ROOT / "branding"
OUT = BRAND / "vk"

INK = (58, 61, 92)
ACCENT = (110, 116, 200)
ACCENT_LIGHT = (143, 148, 219)
ACCENT_DARK = (90, 96, 168)

FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONT_REG = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def trim(im: Image.Image) -> Image.Image:
    box = im.getbbox()
    return im.crop(box) if box else im


def vertical_gradient(size, top, bottom) -> Image.Image:
    w, h = size
    grad = Image.new("RGB", (1, h))
    px = grad.load()
    for y in range(h):
        t = y / max(h - 1, 1)
        px[0, y] = tuple(round(a + (b - a) * t) for a, b in zip(top, bottom))
    return grad.resize((w, h))


def radial_glow(size, center, radius, color, strength=70) -> Image.Image:
    w, h = size
    layer = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(layer)
    steps = 48
    for i in range(steps, 0, -1):
        r = radius * i / steps
        a = int(strength * (1 - i / steps) ** 1.6)
        d.ellipse(
            [center[0] - r, center[1] - r, center[0] + r, center[1] + r],
            fill=a,
        )
    layer = layer.filter(ImageFilter.GaussianBlur(radius / 12))
    tint = Image.new("RGBA", (w, h), (*color, 255))
    tint.putalpha(layer)
    return tint


def dotted_orbit(im: Image.Image, center, radius, count=44, size=2, color=(143, 148, 219, 60)):
    d = ImageDraw.Draw(im)
    import math

    for i in range(count):
        a = 2 * math.pi * i / count
        x = center[0] + radius * math.cos(a)
        y = center[1] + radius * 0.72 * math.sin(a)
        d.ellipse([x - size, y - size, x + size, y + size], fill=color)


def fit_font(draw, text, path, max_size, max_width, min_size=16):
    size = max_size
    while size > min_size:
        font = ImageFont.truetype(path, size)
        if draw.textlength(text, font=font) <= max_width:
            return font
        size -= 1
    return ImageFont.truetype(path, min_size)


def make_avatar(size=400) -> Image.Image:
    bg = vertical_gradient((size, size), (247, 248, 253), (229, 232, 244)).convert("RGBA")
    bg = Image.alpha_composite(bg, radial_glow((size, size), (size * 0.5, size * 0.42), size * 0.7, ACCENT_LIGHT, 55))

    mark = trim(Image.open(BRAND / "sputnik-mark.png").convert("RGBA"))
    target_h = int(size * 0.64)
    mark = mark.resize((round(mark.width * target_h / mark.height), target_h), Image.LANCZOS)
    bg.alpha_composite(mark, ((size - mark.width) // 2, (size - mark.height) // 2 + int(size * 0.01)))
    return bg


def make_cover(w=1590, h=400) -> Image.Image:
    cover = vertical_gradient((w, h), (250, 251, 254), (231, 234, 246)).convert("RGBA")
    cover = Image.alpha_composite(cover, radial_glow((w, h), (w * 0.82, h * 0.35), w * 0.42, ACCENT, 42))
    cover = Image.alpha_composite(cover, radial_glow((w, h), (w * 0.2, h * 0.75), w * 0.3, ACCENT_LIGHT, 30))
    dotted_orbit(cover, (w * 0.90, h * 0.34), w * 0.24, count=52, size=2)
    dotted_orbit(cover, (w * 0.90, h * 0.34), w * 0.285, count=40, size=2, color=(143, 148, 219, 36))

    d = ImageDraw.Draw(cover)

    logo = trim(Image.open(BRAND / "sputnik-logo-horizontal.png").convert("RGBA"))
    logo_h = 104
    logo = logo.resize((round(logo.width * logo_h / logo.height), logo_h), Image.LANCZOS)
    logo_x, logo_y = 250, 44
    cover.alpha_composite(logo, (logo_x, logo_y))

    title = "ИИ-помощник для НКО"
    title_font = fit_font(d, title, FONT_BOLD, 56, 900)
    title_y = 176
    d.text((252, title_y), title, font=title_font, fill=INK)

    sub = "Отвечает по документам организации · 24/7"
    sub_font = fit_font(d, sub, FONT_REG, 27, 900)
    d.text((254, title_y + title_font.size + 26), sub, font=sub_font, fill=ACCENT_DARK)

    site_font = ImageFont.truetype(FONT_BOLD, 19)
    d.text((254, title_y + title_font.size + 74), "spootnik.online", font=site_font, fill=ACCENT)

    line_x = 226
    d.line([(line_x, 84), (line_x, 316)], fill=(201, 205, 232, 180), width=2)
    return cover


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    avatar = make_avatar()
    avatar.save(OUT / "avatar-400.png", optimize=True)

    badge = Image.open(BRAND / "sputnik-logo-light.png").convert("RGB")
    badge.resize((400, 400), Image.LANCZOS).save(OUT / "avatar-400-badge.png", optimize=True)

    cover = make_cover()
    cover.convert("RGB").save(OUT / "cover-1590x400.png", optimize=True)
    print("ok:", OUT / "avatar-400.png", OUT / "cover-1590x400.png")


if __name__ == "__main__":
    main()
