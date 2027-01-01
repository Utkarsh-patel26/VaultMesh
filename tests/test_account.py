"""Signing in, resuming, losing and leaving an account, with a pretend Telegram."""

import asyncio

import pytest
from conftest import read, stream, until

from vaultmesh import engine as E
from vaultmesh.carrier import SignedOut
from vaultmesh.carrier.local import LocalCarrier

KEY = ("1234567", "ab" * 16)


class Account(LocalCarrier):
    """Class attributes play the part of Telegram's servers."""
    user, two_step, valid, down = 1, False, True, 0
    session = "secret-session"

    async def connect(self):
        if type(self).down:
            type(self).down -= 1
            raise ConnectionError("no network")

    async def me(self):
        return {"id": self.user, "name": "U", "username": "", "phone": ""} if self.valid else None

    async def qr(self, show):
        show("tg://login?token=x", 1.0)
        await self.scanned.wait()
        return self.two_step

    async def send_code(self, phone):
        type(self).phone = phone

    async def enter_code(self, code):
        if code != "111":
            raise ValueError("The phone code entered was invalid")
        return self.two_step

    async def enter_password(self, password):
        assert password == "pw"

    async def open_hold(self, saved):
        return {"id": 1, "hash": 2}

    def assume_hold(self, saved):
        assert saved == {"id": 1, "hash": 2}

    async def snapshots(self, after):
        await self.connect()
        return await super().snapshots(after)

    async def sign_out(self):
        type(self).valid = False


class Gated(Account):
    """Like the real carrier: while the saved session connects, calls wait."""
    opening = None

    async def gate(self):
        if self.opening:
            await asyncio.shield(self.opening)

    async def block(self, *a):
        await self.gate()
        return await super().block(*a)

    async def put(self, *a, **k):
        await self.gate()
        return await super().put(*a, **k)

    async def snapshots(self, after):
        await self.gate()
        return await super().snapshots(after)


@pytest.fixture(params=[Account, Gated])
async def start(tmp_path, monkeypatch, request):
    Net = type("Net", (request.param,), {"scanned": asyncio.Event()})
    monkeypatch.setattr(E.Engine, "_client", lambda self, session=None: Net(tmp_path / "net"))
    made = []

    async def make(name="pc"):
        e = E.Engine(tmp_path / name)
        e.config.update(auto_mount=False)
        made.append(e)
        await e.start()
        return e
    make.net = Net
    yield make
    for e in made:
        await e.stop()


async def ready(e):
    await until(lambda: e.status == "ready")


async def test_qr_with_two_step_then_resume(start, tmp_path):
    start.net.two_step = True
    e = await start()
    for bad in (("x", KEY[1]), (KEY[0], "zz")):
        with pytest.raises(ValueError):
            await e.set_app_key(*bad)
    await e.set_app_key(*KEY)
    await e.begin_qr()
    await until(lambda: e.qr)
    start.net.scanned.set()
    await until(lambda: e.status == "password")
    await e.enter_password("pw")
    await ready(e)
    await e.receive("/f", stream(b"data"), 4)
    await e.stop()
    saved = (tmp_path / "pc" / "config.json").read_text()
    assert "secret-session" not in saved and KEY[1] not in saved
    again = await start()
    await ready(again)
    assert await read(again, "/f") == b"data"


async def test_phone_sign_in(start):
    e = await start()
    await e.set_app_key(*KEY)
    with pytest.raises(ValueError):
        await e.begin_phone("123")
    await e.begin_phone("0091 98765-43210")
    assert start.net.phone == "+919876543210"
    with pytest.raises(ValueError):
        await e.enter_code("000")
    await e.enter_code(" 111 ")
    await ready(e)


async def test_offline_start_keeps_trying(start, monkeypatch):
    e = await start()
    await e.set_app_key(*KEY)
    await e.begin_phone("+919876543210")
    await e.enter_code("111")
    for name in ("kept", "other"):
        await e.receive(f"/{name}", stream(name.encode()), len(name))
    e.offline_files.pin(e.manifest.find("/kept"), True)
    await e.offline_files.tend()
    await e.stop()
    start.net.down = 3
    monkeypatch.setattr(E, "RETRY_OFFLINE", 0.3)
    e = await start()
    await ready(e)
    assert e.offline and e.user["name"] == "U"
    assert await read(e, "/kept") == b"kept"  # the list and the kept file work without internet
    with pytest.raises(OSError, match="No internet"):
        await read(e, "/other")
    with pytest.raises(OSError, match="No internet"):
        await e.receive("/new", stream(b"x"), 1)
    e.manifest.move("/kept", "/renamed")
    real = asyncio.sleep
    monkeypatch.setattr(E.asyncio, "sleep", lambda s: real(min(s, 0.01)))
    await until(lambda: not e.offline)
    assert start.net.down == 0 and await read(e, "/other") == b"other"


async def test_first_start_without_internet_keeps_trying(start, monkeypatch):
    e = await start()
    await e.set_app_key(*KEY)
    await e.begin_phone("+919876543210")
    await e.enter_code("111")
    e.manifest.set_local("user", None)  # as after an update from a version that did not remember it
    await e.stop()
    start.net.down = 3
    real = asyncio.sleep
    monkeypatch.setattr(E.asyncio, "sleep", lambda s: real(min(s, 0.01)))
    e = await start()
    await ready(e)
    assert start.net.down == 0 and not e.offline


async def test_ended_session_asks_to_sign_in_but_keeps_the_list(start):
    e = await start()
    await e.set_app_key(*KEY)
    await e.begin_phone("+919876543210")
    await e.enter_code("111")
    await e.receive("/f", stream(b"x"), 1)

    async def ended():
        raise SignedOut("Telegram ended this session.")
    e.spawn(ended(), "x")
    await until(lambda: e.status == "signed-out")
    assert e.config["session"] is None and e.manifest.find("/f")
    await e.begin_phone("+919876543210")
    await e.enter_code("111")
    assert e.status == "ready" and await read(e, "/f") == b"x"


async def test_sign_out_saves_the_list_first(start):
    e = await start()
    await e.set_app_key(*KEY)
    await e.begin_phone("+919876543210")
    await e.enter_code("111")
    await e.receive("/f", stream(b"x"), 1)
    await e.sign_out()
    assert not e.manifest.files() and e.config["session"] is None and e.status == "signed-out"
    start.net.valid = True
    await e.begin_phone("+919876543210")
    await e.enter_code("111")
    assert await read(e, "/f") == b"x"


async def test_another_account_starts_clean(start):
    e = await start()
    await e.set_app_key(*KEY)
    await e.begin_phone("+919876543210")
    await e.enter_code("111")
    await e.receive("/f", stream(b"x"), 1)
    await e._dropped("ended")
    start.net.user = 2
    for f in (e.config.root.parent / "net" / "hold").glob("*"):
        f.unlink()
    await e.begin_phone("+919876543210")
    await e.enter_code("111")
    assert e.status == "ready" and not e.manifest.files()


async def test_cancel_sign_in(start):
    e = await start()
    await e.set_app_key(*KEY)
    await e.begin_qr()
    await until(lambda: e.qr)
    await e.cancel_login()
    assert e.status == "signed-out" and e.qr is None and e.carrier is None


async def test_background_chores_publish_changes(start, monkeypatch):
    monkeypatch.setattr(E, "PUSH_DELAY", 0)
    e = await start()
    await e.set_app_key(*KEY)
    await e.begin_phone("+919876543210")
    await e.enter_code("111")
    await e.receive("/f", stream(b"x"), 1)
    await until(lambda: not e.manifest.local("dirty"), 8)
    assert len(await e.carrier.snapshots(0)) == 1


@pytest.mark.parametrize("start", [Gated], indirect=True)
async def test_files_are_there_before_the_connection(start, monkeypatch):
    e = await start()
    await e.set_app_key(*KEY)
    await e.begin_phone("+919876543210")
    await e.enter_code("111")
    await e.receive("/a", stream(b"abc"), 3)
    await e.stop()
    line = asyncio.Event()

    async def connect(self):
        await line.wait()
    monkeypatch.setattr(start.net, "connect", connect)
    sent = len(list(e.config.root.parent.rglob("*")))
    e = await start()
    await until(lambda: e.status == "ready")
    assert e.manifest.need("/a").size == 3 and not e.state()["offline"]
    reading = asyncio.create_task(read(e, "/a"))
    writing = asyncio.create_task(e.receive("/b", stream(b"new"), 3))
    await asyncio.sleep(0.2)
    assert not reading.done() and not writing.done() and e.manifest.find("/b") is None and sent
    line.set()
    assert await reading == b"abc" and (await writing).size == 3
    assert not e.offline and e._joining is None


@pytest.mark.parametrize("start", [Gated], indirect=True)
async def test_a_session_that_ended_closes_the_files_again(start):
    e = await start()
    await e.set_app_key(*KEY)
    await e.begin_phone("+919876543210")
    await e.enter_code("111")
    await e.receive("/a", stream(b"abc"), 3)
    await e.stop()
    start.net.valid = False
    e = await start()
    await until(lambda: e.config["session"] is None and e.status == "signed-out")
    assert e.config["session"] is None and e._joining is None and e.manifest.find("/a")
