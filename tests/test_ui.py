"""Drives the interface in a real browser (installed Chrome or Edge). Set SHOTS=folder to keep screenshots."""

import asyncio
import io
import os
import random
import shutil
import subprocess
from types import SimpleNamespace

import pytest
from conftest import stream, until

from vaultmesh.server import Server

pw = pytest.importorskip("playwright.async_api")


async def png(seed):
    from PIL import Image
    r = random.Random(seed)
    im = Image.effect_mandelbrot((480, 320), (-2 + r.random(), -1, .5, 1), 60).convert("RGB")
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


@pytest.fixture
async def page(boat):
    e = await boat("Utkarsh")
    r = random.Random(1)
    for path, n in (("/Lectures/week 1.mp4", 900_000), ("/Trips/a.txt", 5), ("/Invoices/march.pdf", 9000),
                    ("/Himalaya drone.mp4", 6_200_000), ("/Interstellar score.flac", 2_400_000), ("/Thesis draft.pdf", 700_000),
                    ("/backup-2026-04.zip", 3_900_000), ("/setup.exe", 1_300_000), ("/budget.xlsx", 60_000), ("/notes.md", 0)):
        data = r.randbytes(n) if n else b"# Packing list\n\n- passport\n- charger\n"
        await e.receive(path, stream(data), len(data))
    for i, name in enumerate(("Ridge at dawn.png", "Camp.png")):
        data = await png(i)
        await e.receive(f"/{name}", stream(data), len(data))
    s = Server(e)
    await s.start()
    async with pw.async_playwright() as p:
        for channel in ("chrome", "msedge"):
            try:
                b = await p.chromium.launch(channel=channel)
                break
            except pw.Error:
                continue
        else:
            pytest.skip("no Chrome or Edge")
        pg = await b.new_page(viewport={"width": 1280, "height": 800})
        pg.set_default_timeout(6000)
        pg.problems = []
        pg.on("pageerror", lambda x: pg.problems.append(str(x)))
        pg.on("console", lambda m: m.type == "error" and "412" not in m.text and "400" not in m.text and pg.problems.append(m.text))
        pg.engine, pg.server = e, s
        await pg.goto(s.url)
        await pg.wait_for_selector("nav, .brand")
        yield pg
        await b.close()
        assert not pg.problems
    await s.stop()


async def holds(page, js):
    for _ in range(100):  # wait_for_function needs eval, which our security policy forbids
        if await page.evaluate(js):
            return
        await page.wait_for_timeout(50)
    raise AssertionError(js)


async def shot(page, name):
    if d := os.environ.get("SHOTS"):
        await page.wait_for_timeout(500)
        await page.screenshot(path=f"{d}/{name}.png")


async def test_files(page, tmp_path):
    e = page.engine
    await page.wait_for_selector(".item >> text=notes.md")
    await page.wait_for_selector(".box")  # drawn one frame after the list
    assert await page.locator(".box").count() == 12
    await page.click(".item >> text=Ridge at dawn.png")
    await holds(page, "document.querySelector('.view img')?.naturalWidth === 480")
    await shot(page, "files")
    await page.click(".item >> text=notes.md")
    await page.wait_for_selector(".view .md li >> text=passport")
    # upload through the picker, twice: the second one is kept beside the first
    f = tmp_path / "hello world.txt"
    f.write_text("hi")
    for _ in range(2):
        await page.set_input_files("#pick", f)
    await page.wait_for_selector(".item >> text=hello world (2).txt")
    # keyboard: new folder, rename, move into it, delete, restore
    await page.click(".item >> text=hello world.txt")
    await page.keyboard.press("F2")
    await page.keyboard.type("renamed")
    await page.keyboard.press("Enter")
    await page.wait_for_selector(".item >> text=renamed.txt")
    await page.click(".item >> text=renamed.txt")
    await page.keyboard.press("Control+x")
    await page.dblclick(".item >> text=Trips")
    await page.wait_for_selector(".item >> text=a.txt")
    await page.keyboard.press("Control+v")
    await page.wait_for_selector(".item >> text=renamed.txt")
    assert e.manifest.find("/Trips/renamed.txt")
    await page.keyboard.press("Control+a")
    await page.keyboard.press("Delete")
    await page.wait_for_selector("text=This folder is empty")
    await shot(page, "empty")
    await page.keyboard.press("2")
    await page.locator(".item", has_text="renamed.txt").get_by_role("button", name="Restore").click()
    await until(lambda: e.manifest.find("/Trips/renamed.txt"))
    await shot(page, "trash")
    # dragging a row onto a folder moves it
    await page.keyboard.press("1")
    await page.keyboard.press("Backspace")
    await page.drag_and_drop(".item:has-text('budget.xlsx')", ".item:has-text('Invoices')")
    await until(lambda: e.manifest.find("/Invoices/budget.xlsx"))
    # palette finds files anywhere
    await page.keyboard.press("Control+k")
    await page.keyboard.type("march")
    await page.wait_for_selector("#palette li >> text=march.pdf")
    await shot(page, "palette")
    await page.keyboard.press("Enter")
    await page.wait_for_selector(".item.on >> text=march.pdf")
    # name clash is reported, not swallowed
    await page.keyboard.press("n")
    await page.keyboard.type("march.pdf")
    await page.keyboard.press("Enter")
    await page.wait_for_selector(".toast.bad >> text=already exists")


async def test_workspaces_vault_and_themes(page):
    e = page.engine
    await page.keyboard.press("3")
    await page.wait_for_selector("text=Import from chats")
    await e.carrier.put("me", "from phone.jpg", "", None, stream(b"x"))
    await page.click(".chat >> text=Saved Messages")
    await page.click("text=Save and import")
    await until(lambda: e.manifest.find("/Telegram/Saved Messages/Photos/from phone.jpg"))
    await shot(page, "channels")
    await page.keyboard.press("4")
    await page.click("text=Create vault")
    await page.fill("dialog input >> nth=0", "a long passphrase")
    await page.fill("dialog input >> nth=1", "a long passphrase")
    await page.click("dialog button.main")
    await page.wait_for_selector("text=Change passphrase")
    assert e.config["seal_uploads"]
    await shot(page, "settings")
    for theme in ("Fog", "Rust", "Kelp", "Aurora"):
        await page.click(f".themes >> text={theme}")
        await holds(page, f"document.body.dataset.theme === '{theme.lower()}'")
        await page.keyboard.press("1")
        await shot(page, f"theme-{theme.lower()}")
        await page.keyboard.press("4")
    e.config.update(master_key=None)
    e._check_lock()
    e.emit()
    await page.fill("input[type=password]", "wrong passphrase")
    await page.keyboard.press("Enter")
    await page.wait_for_selector(".toast.bad")
    await page.fill("input[type=password]", "a long passphrase")
    await page.keyboard.press("Enter")
    await page.wait_for_selector("nav")
    await page.keyboard.press("5")
    await page.wait_for_selector(".log >> text=Vault unlocked")
    await shot(page, "log")


async def test_sign_in_screens(page):
    e = page.engine
    e.status = "signed-out"
    e.emit()
    await page.fill(".tile input >> nth=0", "12")
    await page.fill("input[type=password]", "zz")
    await page.click("text=Save key")
    await page.wait_for_selector(".toast.bad >> text=api_id")
    await shot(page, "key")
    await page.fill(".tile input >> nth=0", "1234567")
    await page.fill("input[type=password]", "0" * 32)
    await page.click("text=Save key")
    await page.wait_for_selector("text=Show QR code")
    e.status, e.qr = "qr", {"url": "tg://login?token=abc", "expires": 1}
    e.emit()
    await holds(page, "document.querySelector('.qr img')?.naturalWidth > 0")
    await shot(page, "qr")
    for status, text in (("code", "Enter the code"), ("password", "Enter your Telegram password"), ("connecting", "Signing in")):
        e.status, e.qr = status, None
        e.emit()
        await page.wait_for_selector(f"h1 >> text={text}")
    e.status = "ready"


async def test_health_versions_and_hold(page):
    e = page.engine
    for text in (b"first draft", b"second draft"):
        await e.receive("/plan.txt", stream(text), len(text))
    await page.click(".item >> text=plan.txt")
    await page.click("text=Bring back")
    await page.wait_for_selector(".view pre >> text=first draft")
    same = random.Random(9).randbytes(300_000)
    e.config.update(share_blocks=False)  # otherwise the second one is never stored
    for name in ("/one.bin", "/Trips/two.bin"):
        await e.receive(name, stream(same), len(same))
    await e.receive("/.env", stream(b"KEY=1"), 5)
    await page.wait_for_selector(".notice >> text=.env looks like")
    await page.keyboard.press("6")
    await page.wait_for_selector("text=is stored more than once")
    await shot(page, "health")
    await page.click("text=Merge duplicates")
    await page.wait_for_selector("text=No file is stored twice")
    await page.click("text=Dismiss")
    e.manifest.set_local("frozen", [{"at": 0, "id": "x", "was": "/x", "version": None}])
    e.emit()
    await page.wait_for_selector("text=Changes are on hold")
    await shot(page, "hold")
    await page.click("text=It was me, continue")
    await page.wait_for_selector("text=Changes are on hold", state="detached")
    await page.keyboard.press("1")
    await page.keyboard.press("p")
    await page.wait_for_selector("body[data-private]")
    await shot(page, "private")


async def test_small_window(page):
    await page.set_viewport_size({"width": 480, "height": 860})
    await page.wait_for_selector(".item")
    assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    await shot(page, "small")


async def test_safety_offline_and_player(page, tmp_path):
    e = page.engine
    docs = tmp_path / "Papers"
    docs.mkdir()
    (docs / "cv.txt").write_text("me")
    os.utime(docs / "cv.txt", (1.6e9, 1.6e9))
    e.history.save()
    await page.keyboard.press("7")
    await page.wait_for_selector("h1 >> text=Go back in time")
    await page.wait_for_selector(".chat >> text=this one")
    await page.click("text=Choose a folder")
    await page.wait_for_selector(".toast.bad")  # no native folder window in a browser
    await page.fill("dialog input", str(docs))
    await page.click("dialog button.main")
    await page.wait_for_selector(".chat >> text=Papers")
    await page.click("text=Back up now")
    await until(lambda: any(n.name == "cv.txt" for n in e.manifest.files()))
    await page.wait_for_selector(".chat small >> text=1 file")
    await e.vault_create("a long passphrase")
    await page.click("text=Make a recovery key")
    await page.fill("dialog input", "a long passphrase")
    await page.click("dialog button.main")
    await page.wait_for_selector("dialog >> text=Write this down")
    key = await page.input_value("dialog input")
    assert len(key) == 39
    await page.click("dialog button.main")
    await page.wait_for_selector("text=A recovery key exists")
    await shot(page, "safety")
    await page.click("text=Lock now")
    await page.click("text=Use the recovery key")
    for i, text in enumerate((key, "a new passphrase", "a new passphrase")):
        await page.fill(f"dialog input >> nth={i}", text)
    await page.click("dialog button.main")
    await page.wait_for_selector("text=Lock now")
    # go back: a folder made since then disappears
    e.manifest.mkdir("/Later")
    await page.click("text=Go back to this")
    await page.click("dialog button.main")
    await until(lambda: e.manifest.find("/Later") is None)
    # keep a file, watch a film with subtitles
    srt = b"1\r\n00:00:01,000 --> 00:00:02,500\r\nPahad mein subah\r\n"
    await e.receive("/Himalaya drone.en.srt", stream(srt), len(srt))
    e.manifest.share(f"watch:{e.manifest.find('/Himalaya drone.mp4').id}", {"t": 754})
    await page.keyboard.press("1")
    await page.click(".item >> text=notes.md")
    await page.click(".item >> text=budget.xlsx")
    await page.click("text=Keep offline")
    await page.wait_for_selector(".item .tag >> text=offline")
    # the pretend film is noise, so hold back the error that replaces the player
    await page.evaluate("addEventListener('error', (x) => x.target.tagName === 'VIDEO' && x.stopImmediatePropagation(), true)")
    await page.click(".item >> text=Himalaya drone.mp4")
    await page.wait_for_selector("text=Continue at 12:34")
    assert await page.evaluate("document.querySelector('track').label") == "en"
    vtt = await page.evaluate("fetch(document.querySelector('track').src).then((r) => r.text())")
    assert vtt.startswith("WEBVTT\n\n1\n00:00:01.000 --> 00:00:02.500")
    await shot(page, "player")
    # pausing
    e.pause(True)
    job = asyncio.create_task(e.receive("/slow.bin", stream(bytes(3_000_000)), 3_000_000))
    await page.wait_for_selector(".move >> text=paused")
    await shot(page, "paused")
    await page.click("text=Resume uploads")
    await job


async def test_a_slow_answer_does_not_replace_the_folder_opened_after_it(page):
    await page.dblclick(".item >> text=Trips")
    await page.wait_for_selector(".item >> text=a.txt")
    slow, answered = [], asyncio.Event()

    async def hold(route):
        if slow:
            return await route.continue_()
        slow.append(route)
        answer = await route.fetch()
        await asyncio.sleep(1)
        await route.fulfill(response=answer)
        answered.set()
    await page.route("**/api/list?path=%2FTrips", hold)
    page.engine.manifest.mkdir("/Elsewhere")  # any change makes the page ask for its folder again
    page.engine.revision += 1
    page.engine.emit()
    await until(lambda: slow)
    await page.keyboard.press("Backspace")
    await page.wait_for_selector(".item >> text=budget.xlsx")
    await answered.wait()
    await page.wait_for_timeout(300)
    assert await page.locator(".item >> text=budget.xlsx").count() == 1


async def test_a_replaced_reload_still_waits_for_the_list(page):
    """Buttons act on the list after reloading it, also when another reload overtakes theirs."""
    await page.wait_for_selector(".item >> text=notes.md")
    held = []

    async def hold(route):
        held.append(route)
        if len(held) == 1:  # the first answer comes back only after another reload has overtaken it
            page.engine.revision += 1
            page.engine.emit()
            await until(lambda: len(held) > 1)
        else:
            await asyncio.sleep(0.8)
        await route.continue_()
    await page.route("**/api/list?path=%2F", hold)
    await page.click(".item >> text=notes.md")
    await page.click("text=Keep offline")
    await page.wait_for_selector("text=Do not keep offline")
    assert len(held) > 1


async def test_a_click_counts_when_the_list_changes_during_it(page):
    row = page.locator(".item", has_text="notes.md")
    spot = await row.bounding_box()
    await page.mouse.move(spot["x"] + 60, spot["y"] + 10)
    await page.mouse.down()
    await page.engine.receive("/zz new.txt", stream(b"x"), 1)  # sorted last, so the row stays under the mouse
    await page.wait_for_timeout(500)
    await page.mouse.up()
    await page.wait_for_selector(".item.on >> text=notes.md")
    await page.wait_for_selector(".item >> text=zz new.txt")


async def test_rules_keys_and_shortcuts(page):
    e = page.engine
    await page.keyboard.press("3")
    await page.click("text=Add a rule")
    await page.fill("dialog input >> nth=0", "/")
    await page.fill("dialog input >> nth=1", r"\.exe$")
    await page.fill("dialog input >> nth=2", "/Programs/{year}")
    await page.click("dialog button.main")
    await page.wait_for_selector(".chat:has-text('/Programs/{year}')")
    await page.keyboard.press("7")
    await page.click("text=Add a rule for a folder")
    await page.fill("dialog input >> nth=0", "/Trips")
    await page.click("dialog button.main")
    await page.wait_for_selector(".chat:has-text('/Trips')")
    await shot(page, "rules")
    await page.keyboard.press("4")
    await page.click("text=Make a key")
    await page.fill("dialog input >> nth=0", "Backup script")
    await page.click("dialog button.main")
    await page.wait_for_selector("dialog >> text=Copy this key now")
    key = await page.input_value("dialog input")
    assert len(key) > 20
    await page.click("dialog button.main")
    await page.wait_for_selector(".chat >> text=Backup script")
    assert key not in await page.content()
    # a shortcut: refused when taken, then changed, then used
    await page.click("[aria-label='Change the shortcut for Trash']")
    await page.keyboard.press("u")
    await page.wait_for_selector("dialog >> text=are used for")
    await page.keyboard.press("t")
    await until(lambda: e.config["shortcuts"].get("go-trash") == "T")
    await page.wait_for_selector("dialog", state="hidden")
    await page.wait_for_selector("[aria-label='Change the shortcut for Trash'] >> text=T")  # the new state arrives on its own
    await shot(page, "settings-new")
    await page.keyboard.press("2")
    await page.wait_for_selector("h1 >> text=Shortcuts")
    await page.keyboard.press("t")
    await page.wait_for_selector("h1 >> text=Trash")


async def test_documents_and_the_stage(page):
    import zipfile
    e = page.engine

    async def pack(path, files):
        f = io.BytesIO()
        with zipfile.ZipFile(f, "w") as z:
            for name, text in files.items():
                z.writestr(name, text)
        await e.receive(path, stream(f.getvalue()), len(f.getvalue()))
    await pack("/letter.docx", {"word/document.xml": "<d><p><t>Dear neighbour</t></p></d>"})
    await pack("/things.zip", {"inside/readme.txt": "hello", "b.bin": "x" * 5000})
    await pack("/book.xlsx", {"xl/worksheets/sheet1.xml": '<s><row><c t="inlineStr"><is><t>Rent</t></is></c><c><v>1200</v></c></row></s>'})
    await e.receive("/evil.md", stream(b"# Hi <img src=x onerror=alert(1)>\n[go](javascript:alert(1))"), 59)
    await page.click(".item >> text=letter.docx")
    await page.wait_for_selector(".view >> text=Dear neighbour")
    await page.click(".item >> text=things.zip")
    await page.wait_for_selector(".view .chat >> text=inside/readme.txt")
    text = await page.evaluate("fetch(document.querySelector('.view a').href).then((r) => r.text())")
    assert text == "hello"
    await page.click(".item >> text=book.xlsx")
    await page.wait_for_selector(".view td >> text=1200")
    await page.click(".item >> text=evil.md")
    await page.wait_for_selector(".view h2")
    assert await page.locator(".view img, .view a").count() == 0
    await page.click(".item >> text=Camp.png")
    await page.keyboard.press("f")
    await page.wait_for_selector("#stage[open] img")
    await shot(page, "stage")
    await page.click("#stage >> text=Next")
    await page.wait_for_selector("#stage h2 >> text=Ridge at dawn.png")
    await page.click("#stage >> text=Close")
    await page.wait_for_selector("#stage", state="hidden")


async def test_library(page):
    e = page.engine
    await page.click(".item >> text=Thesis draft.pdf")
    await page.keyboard.press("Control+a")
    await page.click("text=Rename all")
    await page.select_option("dialog select", "lower")
    await page.wait_for_selector("dialog .chat >> text=camp.png")
    await shot(page, "rename")
    await page.click("dialog >> text=Cancel")
    await page.keyboard.press("Escape")
    await page.click(".item >> text=Thesis draft.pdf")
    await page.click("section[aria-label=Files] >> text=Tag")
    await page.fill("dialog input", "study, 2026")
    await page.click("dialog button.main")
    await page.wait_for_selector(".item .tag >> text=#study")
    await page.click(".facts >> text=#study")
    await page.wait_for_selector("text=Keep this search")
    assert await page.locator(".item").count() == 1
    await page.click("text=Keep this search")
    await page.fill("dialog input", "Studies")
    await page.click("dialog button.main")
    await until(lambda: e.state()["searches"])
    await page.click(".crumbs >> text=All files")
    await page.click(".item >> text=Interstellar score.flac")
    await page.keyboard.press("8")
    await page.wait_for_selector(".pic img")
    await holds(page, "[...document.querySelectorAll('.pic img')].every((i) => i.naturalWidth === 320)")
    await page.click("text=New playlist")
    await page.fill("dialog input", "Evening")
    await page.click("dialog button.main")
    await page.wait_for_selector(".chat >> text=Evening")
    await page.wait_for_selector(".chat >> text=1 file")
    await page.click("text=Read documents and photos")
    await until(lambda: e.config["read_files"])
    await shot(page, "library")
    await page.click(".chat:has-text('Studies') >> text=Open")
    await page.wait_for_selector(".item >> text=Thesis draft.pdf")
    await page.keyboard.press("6")
    await page.wait_for_selector("h1 >> text=Space")
    await page.wait_for_selector("text=Stored on Telegram")


async def test_outside_things(page, tmp_path):
    import zipfile
    e = page.engine
    f = io.BytesIO()
    with zipfile.ZipFile(f, "w") as z:
        for n in ("10.png", "9.png"):
            z.writestr(n, await png(3))
    await e.receive("/story.cbz", stream(f.getvalue()), len(f.getvalue()))
    await page.click(".item >> text=story.cbz")
    await holds(page, "document.querySelector('.comic img')?.naturalWidth === 480")
    assert await page.evaluate("[...document.querySelectorAll('.comic img')].map((i) => i.src.split('name=')[1])") == ["9.png", "10.png"]
    await page.keyboard.press("6")
    await page.wait_for_selector("h1 >> text=Traffic")
    assert await page.locator(".heat rect").count() > 170
    await shot(page, "traffic")
    await page.keyboard.press("7")
    await page.click("text=Save a copy now")
    await page.fill("dialog input", "Before cleaning")
    await page.click("dialog button.main")
    await page.wait_for_selector(".chat >> text=Before cleaning")
    await page.wait_for_selector("h1 >> text=Who opened what")
    await shot(page, "safety-new")
    await page.keyboard.press("4")
    await page.click("text=Add an address")
    await page.fill("dialog input", "https://example.com/notice")
    await page.click("dialog button.main")
    await page.wait_for_selector("dialog >> text=Check notices with this secret")
    await page.click("dialog button.main")
    await page.wait_for_selector(".chat >> text=example.com/notice")
    await shot(page, "settings-outside")


async def test_storages(page, tmp_path):
    e = page.engine
    e._due["fleet"] = float("inf")
    await page.keyboard.press("4")
    for i, name in enumerate(("Black disk", "Home server", "Office cloud")):
        await page.click("text=Connect a storage")
        await page.fill("dialog input >> nth=0", str(tmp_path / f"disk-{i}"))
        await page.fill("dialog input >> nth=1", name)
        await page.click("dialog button.main")
        await page.wait_for_selector(f".chat .name >> text={name}")
    await page.click("text=Protect files with copies")
    await shot(page, "storages-protect")
    await page.click("dialog button.main")
    await page.wait_for_selector("text=Every file has a copy in Black disk, Home server, Office cloud.")
    await shot(page, "storages")
    await e.fleet.tend()
    assert not e.fleet.lacking()
    await page.wait_for_selector("text=Every file has a copy in Black disk, Home server, Office cloud.")
    await page.keyboard.press("7")
    await page.click("section:has(h1:text('Something went wrong?')) button.main")
    await page.click("text=The Telegram account is gone")
    await page.wait_for_selector(".steps li")
    await shot(page, "rescue")
    await page.click("text=Choose the storage")
    await page.wait_for_selector("dialog >> text=Passphrase of the vault")


async def test_sync_and_conflicts(page, tmp_path, monkeypatch):
    monkeypatch.setattr("vaultmesh.sync.SETTLE", 0)
    e, top = page.engine, tmp_path / "Lectures here"
    top.mkdir()
    (top / "plan.txt").write_bytes(b"mine")
    await e.receive("/Lectures/plan.txt", stream(b"drive's"), 7)
    e._due["sync"] = float("inf")
    pair = e.syncs.add(str(top), "/Lectures")
    os.utime(top / "plan.txt", (1, 1))
    await e.syncs.run(pair["id"])
    await page.keyboard.press("7")
    await page.wait_for_selector("text=Changed on both sides: 1 file")
    await shot(page, "sync")
    await page.click(".side >> nth=1 >> text=Keep this one")
    await page.wait_for_selector(".clash", state="detached")
    await e.syncs.run(pair["id"])
    assert (top / "plan.txt").read_bytes() == b"drive's" and len(list(top.glob("plan*"))) == 1
    await page.click("section:has(h1:text('Sync folders')) >> button:text-is('Folders')")
    await page.wait_for_selector("text=There are no folders in it yet.")


async def test_a_film_with_sound_browsers_do_not_play(page, tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("needs ffmpeg")
    film = tmp_path / "f.mkv"
    await asyncio.to_thread(subprocess.run, [ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=d=40:s=640x360:r=24", "-f", "lavfi", "-i", "sine=440:d=40", "-f", "lavfi", "-i", "sine=880:d=40",
                                             "-map", "0:v", "-map", "1:a", "-map", "2:a", "-c:v", "libx264", "-preset", "ultrafast", "-g", "48", "-c:a:0", "ac3", "-c:a:1", "aac",
                                             "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=hin", str(film)], check=True)
    data = film.read_bytes()
    await page.engine.receive("/Lectures/week 0.mkv", stream(data), len(data))
    await page.dblclick(".item >> text=Lectures")
    await page.click(".item >> text=week 0.mkv")
    await holds(page, "document.querySelector('video')?.src.includes('/api/sound')")  # AC3 is converted without asking
    await holds(page, "document.querySelector('video').readyState >= 2")
    await page.evaluate("document.querySelector('video').muted = true")
    await page.click("text=Pictures of the film")
    await page.wait_for_selector(".moments img")
    assert await page.locator(".moments img").count() == 24
    await page.click(".moments button >> nth=18")
    await holds(page, "document.querySelector('video').base > 25 && document.querySelector('video').readyState >= 2")
    await page.evaluate("document.querySelector('video').play()")
    await holds(page, "document.querySelector('video').currentTime > 0.5")
    assert await page.evaluate("document.querySelector('video').webkitAudioDecodedByteCount") > 0
    await page.select_option("label:has-text('Sound') select", label="Hindi")
    await holds(page, "document.querySelector('video').src.includes('track=2') && document.querySelector('video').readyState >= 2")
    assert await page.evaluate("[...document.querySelectorAll('.player .row > *')].every((x) => x.getBoundingClientRect().right <= document.querySelector('.view').getBoundingClientRect().right + 1)")
    await shot(page, "film")


async def test_near_you_and_watching_together(page, boat, monkeypatch, tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("needs ffmpeg")
    film = tmp_path / "f.mp4"
    await asyncio.to_thread(subprocess.run, [ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=d=60:s=320x180:r=12", "-c:v", "libx264", "-preset", "ultrafast", "-movflags", "+faststart", str(film)], check=True)
    e, data = page.engine, film.read_bytes()
    await e.receive("/A film.mp4", stream(data), len(data))
    e.config.update(lan_name="Desk")
    e.lan._secret()
    await e.exchange()
    other = await boat("Laptop")
    other.config.update(lan=True, lan_name="Laptop")
    monkeypatch.setattr("vaultmesh.lan._addresses", lambda: ["127.0.0.1"])
    monkeypatch.setattr(e.lan, "tend", lambda: asyncio.sleep(0))
    for x in (e, other):
        await x.lan.start("127.0.0.1", 0)
    e.config.update(lan=True)
    await e.lan.look([("127.0.0.1", other.lan.port)])
    await other.lan.look([("127.0.0.1", e.lan.port)])
    await other.lan.send_text(e.manifest.clock.device, "See you at 8")
    await page.keyboard.press("4")
    await page.wait_for_selector(".chat >> text=Laptop")
    await page.wait_for_selector("text=See you at 8")
    monkeypatch.setattr("vaultmesh.phone.PORT", 0)
    await page.click("text=Let my phone connect on this network")
    await page.click("text=Connect a phone")
    await page.wait_for_selector("img.qr")
    await page.click("dialog button.main")
    await shot(page, "near")
    other.lan.host("/A film.mp4")
    await other.lan.follow(30, True, "play")
    await page.click("button:text('Watch together')")
    await page.click("dialog button.main")
    await holds(page, "document.querySelector('video')?.currentTime > 29.5 && !document.querySelector('video').paused")
    await other.lan.follow(12, False, "pause")
    await holds(page, "document.querySelector('video').paused && Math.abs(document.querySelector('video').currentTime - 12) < 0.2")
    await page.click("text=Leave")
    await holds(page, "!document.body.innerText.includes('Leave')")
    await page.engine.lan.stop()


async def test_a_folder_passphrase_and_windows_hello(page, monkeypatch):
    e = page.engine
    await e.receive("/Lectures/note.txt", stream(b"for my eyes"), 11)
    await page.click(".item >> text=Lectures")
    await page.click("text=Give it a passphrase")
    for i, word in enumerate(("folder secret", "folder secret")):
        await page.fill(f"dialog input >> nth={i}", word)
    await page.click("dialog button.main")
    await page.wait_for_selector("text=Write this down")
    await page.click("text=I wrote it down")
    await e.reseal()
    await page.click("text=Lock it")
    await page.wait_for_selector("text=This folder is locked")
    await page.dblclick(".item >> text=Lectures")
    await page.click(".item >> text=note.txt")
    await page.wait_for_selector(".view input[type=password]")
    await shot(page, "folder-locked")
    await page.fill(".view input[type=password]", "folder secret")
    await page.keyboard.press("Enter")
    await page.wait_for_selector("text=for my eyes")

    from test_keys import Hello

    from vaultmesh import hello
    device = Hello()
    monkeypatch.setattr(hello, "_Windows", lambda: device)
    monkeypatch.setattr(hello, "sys", SimpleNamespace(platform="win32"))
    e.keys.hello_there = True
    await e.vault_create("long enough")
    await page.keyboard.press("7")
    await page.click(".chat:has-text('Windows Hello') >> text=Set up")
    await page.wait_for_selector("text=Opens the vault on this computer")
    await page.locator("text=Quicker ways in").scroll_into_view_if_needed()
    await shot(page, "ways-in")
    await e.vault_lock()
    await page.wait_for_selector("text=Unlock your vault")
    await shot(page, "vault-locked")
    await page.click("text=Use Windows Hello")
    await page.wait_for_selector("text=Unlock your vault", state="detached")


async def test_hindi(page):
    await page.engine.receive("/Settings", stream(b"x"), 1)  # a file with the name of a button
    await page.keyboard.press("4")
    await page.select_option("label:has-text('Language') select", "hi")
    await page.wait_for_selector("nav >> text=सेटिंग")
    await page.wait_for_selector(".item >> text=Settings")
    await holds(page, "document.documentElement.lang === 'hi'")
    await shot(page, "hindi-files")
    await page.keyboard.press("7")
    await page.wait_for_selector("h1:text('सिंक')")
    await shot(page, "hindi-safety")
    left = await page.evaluate("[...document.querySelectorAll('h1,h2,button')].map((x) => x.textContent).filter((x) => /^[A-Za-z ]{6,}$/.test(x))")
    assert len(left) < 8, left


async def test_drive_for_one_folder(page):
    e = page.engine
    if not e.drive.view()["winfsp"]:
        pytest.skip("no WinFsp or FUSE")
    e.config.update(drives=[{"id": "d1", "folder": e.manifest.find("/Trips").id, "label": "Trips", "letter": "Y"},
                            {"id": "d2", "folder": "gone", "label": "Old", "letter": "X"}])
    e.emit()
    await page.keyboard.press("4")
    await page.wait_for_selector("h2:text('Drives for single folders')")
    await page.wait_for_selector("text=Its folder was deleted")
    await page.locator("h2:text('Drives for single folders')").scroll_into_view_if_needed()
    await shot(page, "single-drives")
    await page.click(".chat:has-text('Old') >> text=Remove")
    await page.wait_for_selector("text=Its folder was deleted", state="detached")
    assert [x["id"] for x in e.config["drives"]] == ["d1"]


async def test_updates(page):
    u = page.engine.updates
    await page.keyboard.press("4")
    await page.wait_for_selector("h1:text('Drive')")
    await holds(page, "![...document.querySelector('#deck').childNodes].some((x) => x.nodeType === 3)")
    u.view = lambda: {"version": "0.1.0", "key": True, "found": {"version": "0.2.0", "notes": "Faster copies.", "size": 90_000_000}, "done": 0, "busy": False,
                      "error": "", "next": None, "ready": "0.2.0", "back": "0.0.9"}
    page.engine.emit()
    await page.wait_for_selector("text=Restart with version 0.2.0")
    await page.locator("h1:text('Updates')").scroll_into_view_if_needed()
    await shot(page, "updates")
    await page.fill("label:has-text('Where new versions are') input", "https://example.org/releases")
    await page.keyboard.press("Tab")
    await until(lambda: page.engine.config["update_from"] == "https://example.org/releases")
    await page.click("text=Go back to version 0.0.9")
    await page.wait_for_selector("text=Your files and settings stay as they are.")


async def test_quick_typing_in_search(page):
    """An answer for the first letters that comes late must not decide what Enter opens."""
    await page.engine.receive("/Trips/mine.txt", stream(b"x"), 1)  # the newest with an m
    await page.evaluate("""() => {
      const json = Response.prototype.json;
      Response.prototype.json = async function () {
        const out = await json.call(this), late = { "q=m": 300, "q=march": 700 }[this.url.split("?")[1]];
        if (late) await new Promise((r) => setTimeout(r, late));
        return out;
      };
    }""")
    await page.keyboard.press("Control+k")
    await page.keyboard.type("march")
    await page.wait_for_timeout(450)
    assert not await page.locator("#palette li >> text=mine.txt").count()
    await page.keyboard.press("Enter")
    await page.wait_for_selector(".item.on >> text=march.pdf")


async def test_large_folder_scroll_and_select(page):
    m = page.engine.manifest
    with m._tx():
        m.mkdir("/Many")
        for i in range(2000):
            m.put(f"/Many/item-{i:04d}.txt", 0, [])
    await page.dblclick(".item >> text=Many")
    await page.wait_for_selector(".item >> text=item-0000.txt")
    assert await page.locator(".item").count() < 100
    await page.keyboard.press("End")
    await page.wait_for_selector(".item.on >> text=item-1999.txt")
    await page.keyboard.press("ArrowUp")
    await page.wait_for_selector(".item.on >> text=item-1998.txt")
    await shot(page, "large-folder")
    await page.keyboard.press("Home")
    await page.wait_for_selector(".item.on >> text=item-0000.txt")
    await page.locator(".list").evaluate("el => el.scrollTop = 34000")
    await page.click(".item >> text=item-1001.txt")
    await page.wait_for_selector(".item.on >> text=item-1001.txt")
    await page.keyboard.press("Control+a")
    count = await page.evaluate("(2000).toLocaleString()")
    await page.wait_for_selector(f"text={count} items")
    assert await page.locator(".item").count() < 100


async def test_a_new_user_is_led_to_the_drive(page, monkeypatch):
    from vaultmesh import drive, tools
    e, asked = page.engine, []
    monkeypatch.setattr(drive, "WINDOWS", True)
    monkeypatch.setattr(drive, "used_letters", set)  # Linux has none to ask for
    monkeypatch.setattr(tools, "winfsp_installed", lambda: bool(asked))

    async def install():
        await asyncio.sleep(1)
        asked.append(1)
    monkeypatch.setattr(tools, "install_winfsp", install)
    e.demo = False
    e.config.update(auto_mount=True)
    e.emit()
    await page.wait_for_selector(".notice >> text=Your drive is almost ready")
    await shot(page, "first-drive")
    await page.click("text=Set up my drive")
    await page.wait_for_selector(".notice >> text=choose Yes")
    await page.wait_for_selector(".notice", state="detached")
    e.demo = True
