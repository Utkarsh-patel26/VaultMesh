"""Local EXIF and 64-bit perceptual fingerprints for seekable image streams."""

import math
from statistics import median


def _coordinate(parts, direction, axis, limit):
    degrees, minutes, seconds = map(float, parts)
    if isinstance(direction, bytes):
        direction = direction.decode("ascii")
    value = degrees + minutes / 60 + seconds / 3600
    if direction not in tuple(axis) or not (0 <= value <= limit and 0 <= minutes < 60 and 0 <= seconds < 60):
        raise ValueError("Invalid GPS data")
    return -value if direction == axis[1] else value


def _place(gps):
    try:
        return {"latitude": _coordinate(gps[2], gps[1], "NS", 90),
                "longitude": _coordinate(gps[4], gps[3], "EW", 180)}
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return None


def _string(value):
    return value.strip(" \0") if isinstance(value, str) else ""


def metadata(file):
    from PIL import Image

    with Image.open(file) as image:
        tags = image.getexif()
        details = tags.get_ifd(34665)
        date = details.get(36867) or tags.get(36867) or details.get(36868) or tags.get(306)
        make, model = _string(tags.get(271)), _string(tags.get(272))
        camera = model if model.casefold().startswith(make.casefold()) else f"{make} {model}".strip()
        return {"date": _string(date) or None, "camera": camera or None,
                "place": _place(tags.get_ifd(34853))}


def phash(file):
    from PIL import Image, ImageOps

    with Image.open(file) as image:
        if image.width * image.height > 40_000_000:
            raise ValueError("Choose a smaller picture")
        image.draft("L", (128, 128))
        small = ImageOps.exif_transpose(image).convert("L").resize((32, 32), Image.Resampling.LANCZOS)
        pixels = small.tobytes()
    basis = [[math.cos(math.pi * (2 * x + 1) * k / 64) for x in range(32)] for k in range(8)]
    rows = [[math.sumprod(pixels[i:i + 32], wave) for wave in basis] for i in range(0, 1024, 32)]
    coeffs = [round(math.sumprod(col, wave), 7) for wave in basis for col in zip(*rows, strict=True)]
    threshold = median(coeffs[1:])
    return f"{sum((v > threshold) << (63 - i) for i, v in enumerate(coeffs)):016x}"


def distance(first, second):
    return (int(first, 16) ^ int(second, 16)).bit_count()


def similar(first, second, threshold=8):
    return distance(first, second) <= threshold
