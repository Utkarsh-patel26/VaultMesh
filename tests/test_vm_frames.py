import io
import subprocess

import av
import pytest
from PIL import Image

from vaultmesh.frames import pictures, remux


@pytest.fixture(scope="module")
def movie(tmp_path_factory):
    file = tmp_path_factory.mktemp("film") / "sample.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=24",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-f", "lavfi", "-i", "sine=frequency=880",
                    "-map", "0:v", "-map", "1:a", "-map", "2:a", "-t", "10", "-c:v", "libx264",
                    "-preset", "ultrafast", "-g", "24", "-c:a", "aac", "-movflags", "+faststart", str(file)],
                   check=True, timeout=30)
    return file.read_bytes()


class Counted(io.BytesIO):
    total = 0

    def read(self, size=-1):
        data = super().read(size)
        self.total += len(data)
        return data


def test_preview(movie):
    source = Counted(movie)
    a, b, c, d = pictures(source, [8, 1, 1, 1.1], 160)
    assert a != b == c != d
    assert Image.open(io.BytesIO(a)).size == (160, 90)
    assert source.total < len(movie) // 2


class Sink:
    def __init__(self):
        self.buffer = bytearray()

    def write(self, data):
        self.buffer.extend(data)
        return len(data)


def packets(raw, index):
    with av.open(io.BytesIO(raw)) as film:
        return [bytes(p) for p in film.demux(film.streams[index]) if p.size]


def test_remux(movie):
    sink = Sink()
    remux(io.BytesIO(movie), sink, 2)
    raw = bytes(sink.buffer)
    assert raw.count(b"moof") >= 2
    assert packets(raw, 0) == packets(movie, 0)
    assert packets(raw, 1) == packets(movie, 2)
    with pytest.raises(ValueError):
        remux(io.BytesIO(movie), Sink(), 0)
