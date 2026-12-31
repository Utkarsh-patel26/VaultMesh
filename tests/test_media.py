"""Films, documents, and storage that is not Telegram."""

import asyncio
import io
import shutil
import subprocess
import zipfile

import aiohttp
import pytest
from conftest import read, stream, until

from vaultmesh import config, media, providers, tools
from vaultmesh.engine import Engine
from vaultmesh.server import Server

FFMPEG = shutil.which("ffmpeg")
SRT = "1\n00:00:01,000 --> 00:00:02,500\nHello <font color=red>there</font>\n\n2\n00:00:03,000 --> 00:00:04,000\nबोलो --> now\n"


async def put(e, path, data):
    return await e.receive(path, stream(data), len(data))


@pytest.mark.skipif(not FFMPEG or not media.available(), reason="needs ffmpeg and PyAV")
@pytest.mark.parametrize("kind,codec", [("mkv", "srt"), ("mkv", "ass"), ("mp4", "mov_text")])
async def test_subtitles_inside_a_film(boat, tmp_path, kind, codec):
    (tmp_path / "s.srt").write_text(SRT, "utf-8")
    film = tmp_path / f"film.{kind}"
    await asyncio.to_thread(subprocess.run, [FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc=d=6:s=320x240:r=10", "-i", str(tmp_path / "s.srt"),
                                             "-c:v", "mpeg4", "-c:s", codec, "-metadata:s:s:0", "language=hin", str(film)], check=True)
    e = await boat()
    n = await put(e, f"/film.{kind}", film.read_bytes())
    about = await e.film(n)
    (sub,) = about["subtitles"]
    assert sub["label"] == "Hindi" and sub["text"] and not sub["ready"] and about["video"][0]["width"] == 320
    await e.film_subtitles(n)
    await until(lambda: not e.transfers, 10)
    assert (await e.film(n))["subtitles"][0]["ready"]
    text = e.shelf.get(f"subs:{e._seen(n)}:{sub['index']}")
    assert text.startswith("WEBVTT") and "00:00:01.000 --> 00:00:02.500\nHello there" in text and "बोलो -> now" in text
    assert "बोलो".encode() not in b"".join(p.read_bytes() for p in (e.config.cache_root / "shelf").iterdir())


async def test_documents_through_the_server(boat):
    e = await boat()
    f = io.BytesIO()
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("word/document.xml", "<d><p><t>First</t></p><p><t>Second</t></p></d>")
        z.writestr("word/media/photo.png", b"\0" * 5_000_000)  # larger than any text member may be
    await put(e, "/letter.docx", f.getvalue())
    await put(e, "/things.zip", f.getvalue())
    await put(e, "/bad.docx", b"PK not really")
    srv = Server(e)
    base = f"http://127.0.0.1:{await srv.start()}"
    key = (await srv.act_make_key("x"))["key"]
    try:
        async with aiohttp.ClientSession(headers={"Authorization": f"Bearer {key}"}) as s:
            async with s.get(base + "/api/document?path=/letter.docx") as r:
                assert (await r.json())["text"].split() == ["First", "Second"]
            async with s.get(base + "/api/document?path=/things.zip") as r:
                assert {m["name"] for m in (await r.json())["members"]} == {"word/document.xml", "word/media/photo.png"}
            async with s.get(base + "/api/document?path=/bad.docx") as r:
                assert r.status == 400 and "cannot be shown" in (await r.json())["error"]
            async with s.get(base + "/api/metrics") as r:
                assert "vaultmesh_files 3" in await r.text()
    finally:
        await srv.stop()


async def other(root, name, options):
    e = Engine(root)
    e.config.update(auto_mount=False)
    await e.use_provider(name, options)
    e._chores.cancel()
    return e


async def test_a_folder_as_storage(tmp_path):
    data = bytes(range(256)) * 9000
    e = await other(tmp_path / "data", "folder", {"path": str(tmp_path / "nas")})
    await put(e, "/x/a.bin", data)
    await e.stop()
    e = Engine(tmp_path / "data")
    await e.start()
    await until(lambda: e.status == "ready", 10)
    assert await read(e, "/x/a.bin") == data
    await e.stop()
    (tmp_path / "nas" / "catalogue.db").unlink()  # comes back from the notes next to the data
    e = await other(tmp_path / "fresh", "folder", {"path": str(tmp_path / "nas")})
    assert await read(e, "/x/a.bin") == data
    with pytest.raises(ValueError):
        await e.use_provider("folder", {"path": str(tmp_path / "z")})
    await e.sign_out()
    assert e.config["provider"] is None and e.status == "signed-out"
    for bad in ({"path": "relative"}, {"path": str(tmp_path / "fresh" / "in")}):
        with pytest.raises(ValueError):
            await e.use_provider("folder", bad)
    await e.stop()


async def test_a_plugin(tmp_path):
    root = tmp_path / "data"
    (root / "plugins").mkdir(parents=True)
    (root / "plugins" / "mine.py").write_text(
        "from vaultmesh.carrier.local import LocalCarrier\ndef make(root, options):\n    return LocalCarrier(root / options['sub'])\n")
    (root / "plugins" / "broken.py").write_text("1/0")
    (root / "plugins" / "short.py").write_text("def make(root, options):\n    return object()\n")
    assert {n["name"] for n in providers.names(root)} == {"folder", "rclone", "mine", "broken", "short"}
    e = await other(root, "mine", {"sub": "kept"})
    await put(e, "/a", b"abc")
    assert await read(e, "/a") == b"abc" and list((root / "kept" / "hold").glob("*.bin"))
    await e.stop()
    for name, words in (("broken", "failed"), ("short", "lacks"), ("none", "no storage")):
        with pytest.raises(ValueError, match=words):
            await providers.make(root, name, {})


@pytest.mark.skipif(not tools.rclone_path(config.home()), reason="run `vaultmesh setup` first")
async def test_storage_through_the_real_rclone(tmp_path, monkeypatch):
    conf = tmp_path / "rclone.conf"
    conf.write_text(f"[far]\ntype = alias\nremote = {(tmp_path / 'far').as_posix()}\n")
    (tmp_path / "far").mkdir()
    monkeypatch.setenv("RCLONE_CONFIG", str(conf))
    exe = tools.rclone_path(config.home())
    monkeypatch.setattr(tools, "rclone_path", lambda root: exe)
    data = bytes(range(256)) * 12000
    e = await other(tmp_path / "data", "rclone", {"remote": "far:"})
    await put(e, "/a.bin", data)
    e.cache.clear()
    assert await read(e, "/a.bin") == data and await read(e, "/a.bin", 700_000, 700_010) == data[700_000:700_010]
    assert len(list((tmp_path / "far").iterdir())) >= 2
    e.manifest.remove("/a.bin")
    await e.empty_trash()
    proc = e.carrier._proc
    await e.stop()
    assert proc.returncode is not None
    with pytest.raises(ValueError):
        await providers.make(tmp_path, "rclone", {"remote": "--config=x"})
