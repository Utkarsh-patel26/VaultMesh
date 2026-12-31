"""Draws the marks, a badge in the lower left corner of an otherwise empty icon: uv run python shell/overlay/draw.py"""

from pathlib import Path

from PIL import Image, ImageDraw

SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)
K = 8  # drawn larger, then shrunk


def badge(size: int, colour: str, strokes: list) -> Image.Image:
    im = Image.new("RGBA", (size * K, size * K))
    d = ImageDraw.Draw(im)
    b = size * (0.62 if size <= 24 else 0.5 if size <= 48 else 0.38) * K  # small icons need the relatively larger mark
    top = size * K - b
    d.ellipse((0, top, b - 1, size * K - 1), fill="white")
    edge = b * 0.08
    d.ellipse((edge, top + edge, b - 1 - edge, size * K - 1 - edge), fill=colour)
    for line in strokes:
        pts = [(x * b, top + y * b) for x, y in line]
        w = b * 0.13
        d.line(pts, fill="white", width=round(w), joint="curve")
        for x, y in pts:
            d.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill="white")
    return im.resize((size, size), Image.LANCZOS)


MARKS = {
    "kept": ("#2f8f5b", [[(.29, .52), (.44, .67), (.72, .35)]]),
    "sending": ("#2f78b7", [[(.5, .74), (.5, .28)], [(.31, .46), (.5, .27), (.69, .46)]]),
    "conflict": ("#c8452f", [[(.5, .26), (.5, .56)], [(.5, .74), (.5, .741)]]),
}

if __name__ == "__main__":
    for name, (colour, strokes) in MARKS.items():
        ims = [badge(s, colour, strokes) for s in SIZES]
        ims[-1].save(Path(__file__).parent / "icons" / f"{name}.ico", sizes=[(s, s) for s in SIZES], append_images=ims[:-1])
