"""Generate assets/fernkam.ico: the fernKam mark, a fern frond inside autofocus brackets.

Same shapes as frontend/static/favicon.svg (64-unit grid), drawn supersampled for crisp
edges, then exported as a multi-size Windows .ico.

Run: python scripts/generate_icon.py [preview.png]
"""
import sys
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "assets" / "fernkam.ico"
S = 1024                 # supersampled canvas
K = S / 64               # one unit of the 64-unit grid
BG, BRACKET, STEM, LEAF = (13, 21, 17), (214, 211, 209), (16, 185, 129), (52, 211, 153)
LEAVES = [(46, 13.5), (39.5, 12.5), (33, 11), (27, 9), (21.5, 6.5)]   # (y, size), as in the SVG


def quad(p0, p1, p2, n=24):
    """Points along a quadratic Bézier."""
    return [((1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * p1[0] + t * t * p2[0],
             (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * p1[1] + t * t * p2[1]) for t in (i / n for i in range(n + 1))]


def cubic(p0, p1, p2, p3, n=24):
    """Points along a cubic Bézier."""
    return [tuple((1 - t) ** 3 * a + 3 * (1 - t) ** 2 * t * b + 3 * (1 - t) * t * t * c + t ** 3 * e
                  for a, b, c, e in zip(p0, p1, p2, p3)) for t in (i / n for i in range(n + 1))]


def draw() -> Image.Image:
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    u = lambda *xy: [(x * K, y * K) for x, y in zip(xy[::2], xy[1::2])]
    d.rounded_rectangle((0, 0, S - 1, S - 1), radius=14 * K, fill=BG)
    w = round(3.2 * K)
    for pts in (u(12, 22, 12, 12, 22, 12), u(42, 12, 52, 12, 52, 22), u(52, 42, 52, 52, 42, 52), u(22, 52, 12, 52, 12, 42)):
        d.line(pts, fill=BRACKET, width=w, joint="curve")
        for x, y in (pts[0], pts[-1]):
            d.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill=BRACKET)
    # stem: the SVG's cubic M32 51 C31 40 33 26 32 13, sampled
    stem = cubic((32, 51), (31, 40), (33, 26), (32, 13), 40)
    # the tip uncurls like a fiddlehead: M32 13 C32 8 38 7.5 38.5 11 C38.8 13.5 36 14.2 35 12.6
    curl = [p for a, b, c, e in (((32, 13), (32, 8), (38, 7.5), (38.5, 11)), ((38.5, 11), (38.8, 13.5), (36, 14.2), (35, 12.6)))
            for p in cubic(a, b, c, e)]
    d.line([(x * K, y * K) for x, y in stem + curl], fill=STEM, width=round(2.6 * K), joint="curve")
    for y, s in LEAVES:
        for dx in (-1, 1):
            top = quad((32, y), (32 + dx * 0.45 * s, y - 0.62 * s), (32 + dx * s, y - 0.62 * s))
            bottom = quad((32 + dx * s, y - 0.62 * s), (32 + dx * 0.5 * s, y - 0.12 * s), (32, y))
            d.polygon([(x * K, yy * K) for x, yy in top + bottom], fill=LEAF)
    return img


if __name__ == "__main__":
    img = draw()
    OUT.parent.mkdir(exist_ok=True)
    img.save(OUT, sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])
    print(f"wrote {OUT}")
    if len(sys.argv) > 1:   # a preview strip: 256, 64, 32, 16 px
        strip = Image.new("RGBA", (256 + 64 + 32 + 16 + 5 * 16, 256 + 32), (40, 40, 40, 255))
        x = 16
        for n in (256, 64, 32, 16):
            strip.alpha_composite(img.resize((n, n), Image.LANCZOS), (x, 16))
            x += n + 16
        strip.save(sys.argv[1])
