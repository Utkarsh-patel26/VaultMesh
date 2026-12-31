import io
import tarfile
import zipfile

import pytest

from vaultmesh.comics import page, pages


@pytest.mark.parametrize("zipped", [True, False])
def test_order(zipped):
    f = io.BytesIO()
    with (zipfile.ZipFile(f, "w") if zipped else tarfile.open(fileobj=f, mode="w")) as archive:
        for name in ["10.png", "9.png", "a.txt"]:
            if zipped:
                archive.writestr(name, b"img")
            else:
                info = tarfile.TarInfo(name)
                info.size = 3
                archive.addfile(info, io.BytesIO(b"img"))
    assert pages(f) == ["9.png", "10.png"]
    assert page(f, "10.png") == b"img"


@pytest.mark.parametrize("name,size", [("../x.jpg", 1), ("a.jpg", 1000000)])
def test_reject(name, size):
    f = io.BytesIO()
    with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, b"x" * size)
    with pytest.raises(ValueError):
        pages(f)
