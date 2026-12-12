"""Generate the application icon (256 px ICO with multiple sizes)."""
from __future__ import annotations

import os

from PIL import Image, ImageDraw


def main() -> None:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    assets = os.path.join(root, "assets")
    os.makedirs(assets, exist_ok=True)

    size = 256
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((8, 8, 248, 248), radius=48, fill=(30, 30, 30, 255))
    draw.rounded_rectangle(
        (8, 8, 248, 248), radius=48, outline=(64, 64, 64, 255), width=3
    )

    colors = [(229, 57, 53), (251, 140, 0), (253, 216, 53), (67, 160, 71)]
    heights = [58, 96, 134, 172]
    for index, (color, height) in enumerate(zip(colors, heights)):
        x0 = 46 + index * 43
        x1 = x0 + 28
        y1 = 206
        y0 = y1 - height
        draw.rounded_rectangle((x0, y0, x1, y1), radius=8, fill=(*color, 255))

    # Small antenna dot and arcs.
    draw.ellipse((118, 30, 138, 50), fill=(67, 160, 71, 255))
    draw.arc((100, 14, 156, 70), start=205, end=335, fill=(67, 160, 71, 255), width=5)

    ico = os.path.join(assets, "icon.ico")
    image.save(ico, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    png = os.path.join(assets, "icon.png")
    image.save(png)
    print(ico)


if __name__ == "__main__":
    main()
