"""맥 앱 아이콘(tools/macapp/icon.icns)과 문서용 그림(docs/images/app-icon.png)을 만든다.

    python tools/make_icon.py

아이콘: 파란 둥근 네모 위에 사진 두 장이 겹쳐 있고, 오른쪽 위에 반짝임이 있다.
Pillow 만 쓴다. 아이콘을 바꾸고 싶으면 이 파일을 고쳐서 다시 실행하면 된다.
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
SIZE = 1024
SCALE = 2                      # 크게 그린 뒤 줄여서 가장자리를 부드럽게 한다
BIG = SIZE * SCALE


def px(value: float) -> int:
    return int(round(value * SCALE))


def gradient(size, top, bottom) -> Image.Image:
    width, height = size
    image = Image.new("RGB", size)
    draw = ImageDraw.Draw(image)
    for y in range(height):
        t = y / max(1, height - 1)
        draw.line([(0, y), (width, y)], fill=tuple(int(round(a + (b - a) * t)) for a, b in zip(top, bottom)))
    return image


def rounded_mask(size, radius) -> Image.Image:
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size[0] - 1, size[1] - 1], radius=radius, fill=255)
    return mask


def card(width: int, height: int, picture: bool) -> Image.Image:
    """흰 테두리가 있는 사진 한 장."""
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    image.paste((255, 255, 255, 255), (0, 0), rounded_mask((width, height), px(40)))
    border = px(30)
    inner = (width - 2 * border, height - 2 * border)
    if picture:
        scene = gradient(inner, (255, 206, 120), (255, 150, 110)).convert("RGBA")   # 노을 하늘
        draw = ImageDraw.Draw(scene)
        sun = px(46)
        cx, cy = int(inner[0] * 0.70), int(inner[1] * 0.36)
        draw.ellipse([cx - sun, cy - sun, cx + sun, cy + sun], fill=(255, 244, 214, 255))
        w, h = inner
        draw.polygon([(-px(10), h), (int(w * 0.36), int(h * 0.42)), (int(w * 0.74), h)], fill=(58, 106, 196, 255))      # 뒤쪽 산
        draw.polygon([(int(w * 0.34), h), (int(w * 0.68), int(h * 0.56)), (w + px(10), h)], fill=(36, 78, 160, 255))    # 앞쪽 산
    else:
        scene = gradient(inner, (214, 228, 252), (186, 206, 246)).convert("RGBA")
    image.paste(scene, (border, border), rounded_mask(inner, px(18)))
    return image


def place(canvas: Image.Image, layer: Image.Image, center, angle: float, shadow: int = 70) -> None:
    turned = layer.rotate(angle, resample=Image.BICUBIC, expand=True)
    x, y = int(center[0] - turned.width / 2), int(center[1] - turned.height / 2)
    if shadow:
        dark = Image.new("RGBA", turned.size, (10, 30, 90, 0))
        dark.putalpha(turned.getchannel("A").point(lambda a: int(a * shadow / 255)))
        pad = px(40)
        blurred = Image.new("RGBA", (turned.width + 2 * pad, turned.height + 2 * pad), (0, 0, 0, 0))
        blurred.paste(dark, (pad, pad))
        blurred = blurred.filter(ImageFilter.GaussianBlur(px(14)))
        canvas.alpha_composite(blurred, (x - pad, y - pad + px(14)))
    canvas.alpha_composite(turned, (x, y))


def sparkle(canvas: Image.Image, center, radius: int, color) -> None:
    """네 갈래 반짝임."""
    cx, cy = center
    points = []
    for i in range(8):
        r = radius if i % 2 == 0 else radius * 0.26
        a = math.pi / 4 * i - math.pi / 2
        points.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    ImageDraw.Draw(canvas).polygon(points, fill=color)


def build() -> Image.Image:
    canvas = Image.new("RGBA", (BIG, BIG), (0, 0, 0, 0))
    # 바탕: macOS 아이콘 규격(1024 중 824 크기의 둥근 네모)과 아래 그림자
    box, offset, radius = px(824), px(100), px(186)
    shadow = Image.new("RGBA", (BIG, BIG), (0, 0, 0, 0))
    shadow.paste((0, 0, 0, 90), (offset, offset + px(12)), rounded_mask((box, box), radius))
    canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(px(18))))
    base = gradient((box, box), (92, 158, 255), (38, 92, 222)).convert("RGBA")
    canvas.paste(base, (offset, offset), rounded_mask((box, box), radius))
    # 사진 두 장
    place(canvas, card(px(440), px(350), picture=False), (px(468), px(500)), 11)
    place(canvas, card(px(470), px(372), picture=True), (px(540), px(560)), -5)
    # 반짝임
    sparkle(canvas, (px(742), px(292)), px(78), (255, 255, 255, 255))
    sparkle(canvas, (px(826), px(398)), px(34), (255, 255, 255, 235))
    return canvas.resize((SIZE, SIZE), Image.LANCZOS)


def main() -> None:
    icon = build()
    icns = ROOT / "tools" / "macapp" / "icon.icns"
    icon.save(icns, format="ICNS")
    preview = ROOT / "docs" / "images" / "app-icon.png"
    icon.resize((256, 256), Image.LANCZOS).save(preview, optimize=True)
    print("만들었습니다:", icns.relative_to(ROOT), "/", preview.relative_to(ROOT))


if __name__ == "__main__":
    main()
