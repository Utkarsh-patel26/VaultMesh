"""The Telegram carrier against a stand-in for Telethon's client: same calls, no network."""

import random
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from conftest import stream
from telethon import errors, functions, types

from vaultmesh.carrier import Gone, SignedOut
from vaultmesh.carrier import telegram as T
from vaultmesh.sealing import BLOCK


def flood(seconds):
    return errors.FloodWaitError(None, capture=seconds)


class FakeClient:
    def __init__(self):
        self.parts, self.msgs, self.trouble, self.requests = {}, {}, [], []
        self.fresh = 0

    def is_connected(self):
        return True

    async def __call__(self, req):
        self.requests.append(req)
        if self.trouble:
            raise self.trouble.pop(0)
        if isinstance(req, functions.upload.SaveBigFilePartRequest | functions.upload.SaveFilePartRequest):
            assert len(req.bytes) <= BLOCK
            self.parts.setdefault(req.file_id, {})[req.file_part] = req.bytes
            return True
        raise AssertionError(req)

    async def send_file(self, peer, handle, *, caption, attributes, **_):
        got = self.parts[handle.id]
        assert sorted(got) == list(range(handle.parts))
        data = b"".join(got[i] for i in range(handle.parts))
        assert isinstance(handle, types.InputFileBig) == (len(data) > T.SMALL)
        doc = types.Document(id=len(self.msgs) + 1, access_hash=1, file_reference=b"0", date=datetime.now(UTC),
                             mime_type="application/octet-stream", size=len(data), dc_id=2, attributes=attributes)
        m = SimpleNamespace(id=doc.id, media=types.MessageMediaDocument(document=doc), data=data, message=caption,
                            date=datetime.now(UTC))
        self.msgs[m.id] = m
        return m

    async def get_messages(self, peer, ids):
        self.fresh += 1
        return self.msgs.get(ids)

    def iter_download(self, media, *, offset, request_size, limit):
        client = self

        class It:
            async def __aiter__(self):
                if client.trouble:
                    raise client.trouble.pop(0)
                yield client.msgs[media.document.id].data[offset:offset + request_size]

            async def close(self):
                pass
        return It()


@pytest.fixture
def tg(monkeypatch):
    waits = []
    c = T.TelegramCarrier(1, "0" * 32, on_wait=waits.append)
    c.client, c.waits = FakeClient(), waits
    c.lanes = []

    async def lane():
        lane = SimpleNamespace(up=True, sent=0)

        async def send(req):
            lane.sent += 1
            return await c.client(req)

        async def disconnect():
            lane.up = False
        lane.send, lane.disconnect, lane.is_connected = send, disconnect, lambda: lane.up
        c.lanes.append(lane)
        return lane
    c._open_lane = lane
    c._peers["hold"] = types.InputPeerChannel(1, 1)

    async def nap(_):
        c._blocked_until = 0
    monkeypatch.setattr(T.asyncio, "sleep", nap)
    return c


async def fetch(tg, msg, size):
    return b"".join([await tg.block("hold", msg, i) for i in range(-(-size // BLOCK))])


@pytest.mark.parametrize("size", [1, BLOCK, BLOCK + 1, T.SMALL, T.SMALL + 1, 11 * 1024 * 1024 + 5])
@pytest.mark.parametrize("known", [True, False])
async def test_upload_and_read_back(tg, size, known):
    data = random.Random(size).randbytes(size)
    seen = []
    msg = await tg.put("hold", "f", "cap", size if known else None, stream(data, 700_001), seen.append)
    assert await fetch(tg, msg, size) == data
    assert seen[-1] == size
    total = -(-size // BLOCK)
    declared = {r.file_total_parts for r in tg.client.requests if isinstance(r, functions.upload.SaveBigFilePartRequest)}
    assert declared <= ({total} if known else {total, -1})
    if declared and not known:
        last = max(tg.client.requests, key=lambda r: r.file_part)
        assert last.file_total_parts == total


async def test_waits_out_floods_and_hiccups(tg):
    tg.client.trouble = [flood(30), ConnectionError(), errors.ServerError(None, "x")]
    data = b"z" * 3_000_000
    msg = await tg.put("hold", "f", "", len(data), stream(data))
    assert await fetch(tg, msg, len(data)) == data and tg.waits == [30]


async def test_gives_up_on_endless_floods(tg):
    tg.client.trouble = [flood(3600)] * 9
    with pytest.raises(OSError, match="wait 60 more minutes"):
        await tg.put("hold", "f", "", 3, stream(b"abc"))


async def test_expired_reference_is_refetched(tg):
    msg = await tg.put("hold", "f", "", 3, stream(b"abc"))
    tg.client.trouble = [errors.FileReferenceExpiredError(None)]
    assert await tg.block("hold", msg, 0) == b"abc" and tg.client.fresh == 1


async def test_missing_message_and_dead_session(tg):
    with pytest.raises(Gone):
        await tg.block("hold", 99, 0)
    tg.client.trouble = [errors.AuthKeyUnregisteredError(None)]
    with pytest.raises(SignedOut):
        await tg.put("hold", "f", "", 3, stream(b"abc"))


async def test_short_source_fails(tg):
    with pytest.raises(OSError, match="stopped"):
        await tg.put("hold", "f", "", 10, stream(b"abc"))


def test_describe_names_and_filters():
    def msg(attrs, mime="video/mp4"):
        doc = types.Document(1, 1, b"", datetime.now(UTC), mime, 5, 2, attrs)
        return SimpleNamespace(id=7, media=types.MessageMediaDocument(document=doc), message="", date=datetime.now(UTC))
    voice = types.DocumentAttributeAudio(1, voice=True)
    song = types.DocumentAttributeAudio(1, title="T", performer="P")
    assert T.describe(msg([types.DocumentAttributeFilename("a.mp4")]), True).name == "a.mp4"
    assert T.describe(msg([song], "audio/mpeg"), True).name == "P - T.mp3"
    assert T.describe(msg([voice], "audio/ogg"), True) is None
    assert T.describe(msg([voice], "audio/ogg"), False).name.startswith("audio_")
    assert T.describe(msg([types.DocumentAttributeSticker("", types.InputStickerSetEmpty())]), False) is None


async def test_uploads_share_several_connections(tg):
    data = bytes(20 * 1024 * 1024)
    await tg.put("hold", "f", "", len(data), stream(data))
    assert len(tg.lanes) == T.LANES and all(x.sent >= 2 for x in tg.lanes)
    tg.lanes[0].up = False  # a dropped connection is replaced
    await tg.put("hold", "f", "", len(data), stream(data))
    assert len(tg.lanes) == T.LANES + 1
    tg._rest_lanes()
    await tg._closing
    assert not any(x.up for x in tg.lanes) and not any(tg._lanes)


async def test_uploads_work_without_extra_connections(tg):
    async def refused():
        raise ConnectionError
    tg._open_lane = refused
    data = bytes(range(256)) * 50_000
    msg = await tg.put("hold", "f", "", len(data), stream(data))
    assert tg.client.msgs[msg].data == data


async def test_waits_for_free_accounts_do_not_lose_the_file(tg):
    """Telegram slows accounts without Premium with another error than its usual wait, for uploads and downloads."""
    data = random.Random(3).randbytes(T.SMALL + BLOCK)
    tg.client.trouble = [errors.FloodPremiumWaitError(None, capture=1) for _ in range(3)]
    m = await tg.put("hold", "a.bin", "", len(data), stream(data))
    assert tg.client.msgs[m.id if hasattr(m, "id") else m].data == data
    assert tg.width < T.PARALLEL_UPLOADS and tg._blocked_until == 0.0  # slower, and nothing else has to stand still


async def test_calls_wait_for_the_connection(tg):
    import asyncio
    tg.opening = asyncio.get_running_loop().create_future()
    going = asyncio.create_task(tg.put("hold", "a", "", 1, stream(b"x")))
    for _ in range(5):
        await asyncio.wait([going], timeout=0.01)
    assert not going.done() and not tg.client.requests
    gate, tg.opening = tg.opening, None
    gate.set_result(None)
    await going


def test_a_slow_line_gets_few_pieces_and_a_fast_one_many(tg):
    for _ in range(40):
        tg._pace(0.2)
    assert tg.width == T.PARALLEL_UPLOADS
    for _ in range(60):
        tg._pace(9)
    assert tg.width == T.LEAST_WIDTH


async def test_concurrent_reads_share_one_location_lookup(tg, monkeypatch):
    import asyncio

    msg = await tg.put("hold", "f", "", 3, stream(b"abc"))
    tg._media.clear()
    gate = asyncio.Event()
    real = tg.client.get_messages

    async def slow(*a, **kw):
        await gate.wait()
        return await real(*a, **kw)

    monkeypatch.setattr(tg.client, "get_messages", slow)
    tasks = [asyncio.create_task(tg.block("hold", msg, 0)) for _ in range(5)]
    asyncio.get_running_loop().call_later(0.01, gate.set)
    assert await asyncio.gather(*tasks) == [b"abc"] * 5
    assert tg.client.fresh == 1


async def test_tiny_upload_uses_open_connection(tg):
    await tg.put("hold", "f", "", None, stream(b"abc"))
    assert not tg.lanes


async def test_only_ends_of_confirmed_uploads_are_cached(tg):
    data = random.Random(15).randbytes(BLOCK * 3 + 12)
    cached = {}
    tg.on_block = cached.__setitem__
    with pytest.raises(OSError):
        await tg.put("hold", "f", "", len(data) + 1, stream(data, BLOCK))
    assert not cached
    msg = await tg.put("hold", "f", "", None, stream(data, BLOCK))
    assert cached == {("hold", msg, 0): data[:BLOCK], ("hold", msg, 3): data[-12:]}


async def test_sync_reuses_recent_telegram_locations(tg, monkeypatch):
    msg = await tg.put("hold", "f", "", 3, stream(b"abc"))
    m = tg.client.msgs[msg]
    m.file = SimpleNamespace(name="f")
    tg._media.clear()

    async def messages(peer, **options):
        assert "ids" not in options
        return [] if "filter" in options else [m]

    monkeypatch.setattr(tg.client, "get_messages", messages)
    assert await tg.snapshots(0) == []
    assert await tg.block("hold", msg, 0) == b"abc"
