import asyncio
import base64
import json
import zipfile
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts import release
from vaultmesh import updates


class Cut(BaseException):
    """The power goes."""


def program(folder: Path, version: str) -> Path:
    (folder / "_internal/web").mkdir(parents=True)
    (folder / updates.exe_name()).write_text(f"program {version}")
    (folder / "_internal/lib.txt").write_text(f"library {version}")
    (folder / f"_internal/web/only in {version}.txt").write_text(version)
    return folder


def runs(app: Path) -> str:
    """The version whose files are all in place, and nothing of another."""
    v = (app / updates.exe_name()).read_text().split()[1]
    assert (app / "_internal/lib.txt").read_text() == f"library {v}"
    assert [p.name for p in (app / "_internal/web").iterdir()] == [f"only in {v}.txt"]
    return v


@pytest.fixture
def world(tmp_path):
    app = program(tmp_path / "app", "1.0")
    (app / "portable").touch()
    (app / "data").mkdir()
    (app / "data/mine.db").write_text("precious")
    key = Ed25519PrivateKey.generate()
    release.pack(program(tmp_path / "build", "1.1"), tmp_path / "out", key, "1.1", "Better")
    return app, str(tmp_path / "out"), release.public(key), key


def untouched(app):
    return (app / "data/mine.db").read_text() == "precious" and (app / "portable").exists()


async def test_there_and_back(world):
    app, source, key, _ = world
    r = await updates.check(source, "1.0", key)
    assert (r["version"], r["notes"]) == ("1.1", "Better")
    assert await updates.check(source, "1.1", key) is None
    assert await updates.check(source, "2.0", key) is None, "never to an older one"
    await updates.fetch(source, r, app)
    assert updates.kept(app) == ["1.1"] and runs(app) == "1.0"
    updates.change(app, "1.1", "1.0")
    assert runs(app) == "1.1" and untouched(app) and updates.kept(app) == ["1.1", "1.0"]
    updates.change(app, "1.0", "1.1")
    assert runs(app) == "1.0" and untouched(app)
    updates.tidy(app, "1.0")
    assert sorted(p.name for p in (app / "versions").iterdir()) == ["1.0", "1.0.json", "1.1", "1.1.json"]


async def test_only_the_owners_releases(world, tmp_path):
    app, source, key, own = world
    notice = Path(source) / updates.notice()
    box = json.loads(notice.read_text())
    good = notice.read_bytes()
    with pytest.raises(updates.Refused, match="not signed"):
        await updates.check(source, "1.0", release.public(Ed25519PrivateKey.generate()))
    with pytest.raises(updates.Refused, match="no key"):
        await updates.check(source, "1.0", "")
    for bad in ({**box, "payload": box["payload"].replace("1.1", "9.9")}, {**box, "signature": ""}, {"payload": box["payload"]}, [], {"payload": 1, "signature": 2}):
        notice.write_text(json.dumps(bad))
        with pytest.raises(updates.Refused):
            await updates.check(source, "1.0", key)
    text = box["payload"].replace(updates.system(), "other-system")
    notice.write_text(json.dumps({"payload": text, "signature": base64.b64encode(own.sign(updates.SIGNED + text.encode())).decode()}))
    with pytest.raises(updates.Refused, match="another system"):
        await updates.check(source, "1.0", key)
    notice.write_bytes(good)
    r = await updates.check(source, "1.0", key)
    parcel = Path(source) / r["file"]
    whole = parcel.read_bytes()
    for raw in (whole[:-1], whole + b"x", whole[:50] + bytes([whole[50] ^ 1]) + whole[51:]):
        parcel.write_bytes(raw)
        with pytest.raises(updates.Refused, match="damaged"):
            await updates.fetch(source, r, app)
        assert updates.kept(app) == [] and not (app / "versions/.parcel.zip").exists()
    assert runs(app) == "1.0" and untouched(app)


@pytest.mark.parametrize("name", ["../evil.txt", "/evil.txt", "C:/evil.txt", "a\\..\\evil.txt", "data/mine.db", "Data-demo/x", "portable", "versions/x", ".change.json"])
def test_files_in_wrong_places(tmp_path, name):
    versions = tmp_path / "app/versions"
    versions.mkdir(parents=True)
    with open(tmp_path / "z.zip", "w+b") as f:
        with zipfile.ZipFile(f, "w") as z:
            info = zipfile.ZipInfo("x")
            info.filename = name
            z.writestr(info, "bad")
        with pytest.raises(updates.Refused):
            updates._unpack(f, versions, "1.1")
    assert updates.kept(tmp_path / "app") == [] and not list(tmp_path.rglob("evil*"))


async def test_cut_off_at_every_step(world, monkeypatch):
    app, source, key, _ = world
    await updates.fetch(source, await updates.check(source, "1.0", key), app)
    real, write, steps, stop = Path.rename, updates._write, 0, 0

    def step():
        nonlocal steps
        steps += 1
        if steps == stop:
            raise Cut

    def rename(a, b):
        step()
        out = real(a, b)
        step()
        return out

    def noted(*a):
        step()
        write(*a)
        step()
    monkeypatch.setattr(Path, "rename", rename)
    monkeypatch.setattr(updates, "_write", noted)
    for stop in range(1, 100):
        here, there = ("1.0", "1.1") if stop % 2 else ("1.1", "1.0")
        assert runs(app) == here
        steps = 0
        try:
            updates.change(app, there, here)
        except Cut:
            steps = 1000
            updates.change(app, there, here)
        else:
            assert steps >= 8
            break
        assert runs(app) == there and untouched(app) and there in updates.kept(app)
        steps = 1000
        if here not in updates.kept(app):  # the way back may be lost, never what runs
            program(app / "versions" / here, here)
            write(app / f"versions/{here}.json", updates._listing(app / "versions" / here))
    assert stop > 8


@pytest.mark.parametrize("fails", [1, 2, 3, 4])
async def test_a_file_in_use_puts_everything_back(world, monkeypatch, fails):
    app, source, key, _ = world
    await updates.fetch(source, await updates.check(source, "1.0", key), app)
    real, n = updates._move, 0

    def move(a, b, until):
        nonlocal n
        n += 1
        if n == fails:
            raise PermissionError("in use")
        real(a, b, until)
    monkeypatch.setattr(updates, "_move", move)
    with pytest.raises(PermissionError):
        updates.change(app, "1.1", "1.0", patience=0)
    assert runs(app) == "1.0" and untouched(app) and not (app / "versions" / updates.JOURNAL).exists()
    updates.change(app, "1.1", "1.0")
    assert runs(app) == "1.1"


async def test_a_damaged_copy_is_not_used(world):
    app, source, key, _ = world
    await updates.fetch(source, await updates.check(source, "1.0", key), app)
    (app / "versions/1.1/_internal/lib.txt").write_text("changed")
    with pytest.raises(updates.Refused, match="damaged"):
        updates.change(app, "1.1", "1.0")
    assert runs(app) == "1.0"


def test_the_key_file(tmp_path):
    f = tmp_path / "own.key"
    assert len(base64.b64decode(release.new_key(f, "a word"))) == 32 and b"ENCRYPTED" in f.read_bytes()
    with pytest.raises(FileExistsError):
        release.new_key(f, "")
    with pytest.raises(SystemExit, match="outside"):
        release.new_key(Path(__file__).with_name("own.key"), "")


async def test_the_engine_fetches_by_itself(world, boat, monkeypatch):
    app, source, key, _ = world
    monkeypatch.setattr(updates, "KEY", key)
    monkeypatch.setattr(updates.opened, "__defaults__", (key,))
    monkeypatch.setattr(updates.check, "__defaults__", ("1.0", key))
    monkeypatch.setattr(updates, "__version__", "1.0")
    e = await boat("one")
    assert e.updates.view() is None, "from its sources, Git updates it"
    e.updates.app = app
    e.config.update(update_from=source)
    await e.updates.tend()
    assert e.updates.view()["ready"] == "1.1" and not e.updates.error
    began = []
    monkeypatch.setattr(updates, "begin", lambda *a: began.append(a))
    e.updates.leave(False, [])
    assert not began, "not while the computer shuts down"
    e.updates.leave(True, ["--port", "1"])
    e.updates.choose("1.1")
    e.updates.leave(True, ["--port", "1"])
    assert began == [(app, "1.1", False, []), (app, "1.1", True, ["--port", "1"])]
    e.config.update(update_from=str(app / "nothing"))
    assert not await e.updates.look() and "could not be fetched" in e.updates.error
    for bad in ("http://example.org/x", "relative/folder"):
        with pytest.raises(ValueError, match="https"):
            updates.valid_source(bad)
    await asyncio.sleep(0)
