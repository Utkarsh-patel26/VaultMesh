import io

from PIL import Image, ImageDraw

from vaultmesh import photos


def picture(flip=False, quality=90, exif=None):
    f = io.BytesIO()
    im = Image.new("RGB", (160, 120), "white")
    ImageDraw.Draw(im).ellipse((10, 8, 90, 80), fill="black")
    if flip:
        im = im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    im.save(f, "JPEG", quality=quality, exif=exif or b"")
    return f


def test_exif():
    tags = Image.Exif()
    tags[271], tags[272] = "Example", "Example 42"
    tags[34665] = {36867: "2020:11:10 09:08:07"}
    tags[34853] = {1: "S", 2: (12.0, 30.0, 0.0), 3: "E", 4: (77.0, 0.0, 0.0)}
    assert photos.metadata(picture(exif=tags)) == {
        "date": "2020:11:10 09:08:07", "camera": "Example 42",
        "place": {"latitude": -12.5, "longitude": 77.0}}


def test_missing():
    assert photos.metadata(picture()) == dict.fromkeys(["date", "place", "camera"])
    assert photos._place({1: "N", 2: (91, 0, 0)}) is None


def test_similarity():
    f = picture()
    original = photos.phash(f)
    assert len(original) == 16 and photos.distance(original, photos.phash(f)) == 0
    assert photos.similar(original, photos.phash(picture(quality=55)))
    assert not photos.similar(original, photos.phash(picture(flip=True)))
