"""The real carrier: a Telegram user account over MTProto (Telethon)."""

import asyncio
import copy
import random
import time
from collections import OrderedDict, deque

from telethon import TelegramClient, errors, functions, types, utils
from telethon.network import MTProtoSender
from telethon.sessions import StringSession
from telethon.tl.alltlobjects import LAYER

from .. import __version__
from ..sealing import BLOCK
from . import FOLDER_MARK, HOLD_MARK, SNAPSHOT, Chat, Gone, Media, SignedOut, is_hold, reblock

SMALL = 10 * 1024 * 1024        # Telegram wants the "big file" calls above this
LANES = 16                      # extra connections for uploading: one carries only about 2.5 MB/s, whatever the line can do
PARALLEL_UPLOADS = LANES * 2    # more in flight on one connection makes it slower, not faster
FIRST_UPLOADS = 8               # a slow line would otherwise queue 16 MB, and nothing else on the computer gets through
BRISK, SLUGGISH = 1.5, 4.0      # seconds a piece takes: below, one more at once; above, one less
LANE_IDLE = 60
PARALLEL_DOWNLOADS = 8
LEAST_WIDTH, WIDEN_EVERY = 2, 15   # after trouble, one more piece at once every so many seconds
MAX_FLOOD_WAIT = 3 * 3600
LOCATION_TTL = 30 * 60
ABOUT = "Files stored by VaultMesh. Deleting messages here deletes files. "
HICCUPS = (ConnectionError, asyncio.TimeoutError, OSError, errors.ServerError, errors.TimedOutError)
DEAD_SESSION = (errors.AuthKeyUnregisteredError, errors.AuthKeyDuplicatedError, errors.SessionRevokedError,
                errors.SessionExpiredError, errors.UserDeactivatedError, errors.UserDeactivatedBanError)
EXTENSIONS = {"video/mp4": ".mp4", "video/quicktime": ".mov", "video/x-matroska": ".mkv", "video/webm": ".webm",
              "audio/mpeg": ".mp3", "audio/ogg": ".ogg", "audio/mp4": ".m4a", "audio/flac": ".flac",
              "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "application/pdf": ".pdf",
              "application/zip": ".zip"}


def describe(msg, only_files: bool) -> Media | None:
    """The file inside a message. Stickers never count; voice notes, GIFs and round videos are skipped
    when `only_files` is set."""
    media, date = msg.media, msg.date.timestamp()
    when = msg.date.astimezone().strftime("%Y-%m-%d_%H%M%S")
    if isinstance(media, types.MessageMediaPhoto) and isinstance(media.photo, types.Photo):
        size = utils._photo_size_byte_count(media.photo.sizes[-1])
        return Media(msg.id, f"photo_{when}_{msg.id}.jpg", size, "image/jpeg", date, msg.message or "") if size else None
    if not isinstance(media, types.MessageMediaDocument) or not isinstance(media.document, types.Document):
        return None
    doc = media.document
    at = {type(a): a for a in doc.attributes}
    audio, video = at.get(types.DocumentAttributeAudio), at.get(types.DocumentAttributeVideo)
    if types.DocumentAttributeSticker in at:
        return None
    if only_files and (types.DocumentAttributeAnimated in at or (audio and audio.voice) or (video and video.round_message)):
        return None
    mime = (doc.mime_type or "").split(";")[0].strip().lower()
    named = at.get(types.DocumentAttributeFilename)
    if named and named.file_name:
        name = named.file_name
    elif audio and (audio.performer or audio.title):
        name = " - ".join(x for x in (audio.performer, audio.title) if x) + EXTENSIONS.get(mime, ".mp3")
    else:
        name = f"{'video' if video else 'audio' if audio else 'file'}_{when}_{msg.id}{EXTENSIONS.get(mime, '')}"
    return Media(msg.id, name, doc.size, mime, date, msg.message or "")


class TelegramCarrier:
    def __init__(self, api_id: int, api_hash: str, session: str | None = None, on_wait=lambda seconds: None,
                 on_block=lambda key, data: None):
        self.client = TelegramClient(
            StringSession(session), api_id, api_hash, device_model="VaultMesh", app_version=__version__,
            system_version="Desktop", connection_retries=2, retry_delay=2, auto_reconnect=True,
            flood_sleep_threshold=0)
        self.on_wait = on_wait
        self.on_block = on_block
        self._blocked_until = 0.0
        self._peers: dict[str, object] = {}
        self._media: OrderedDict[tuple[str, int], tuple[object, float]] = OrderedDict()
        self._locating: dict[tuple[str, int], asyncio.Task] = {}
        self._downloads = asyncio.Semaphore(PARALLEL_DOWNLOADS)
        self._phone: tuple[str, str] | None = None
        self._lanes: list[MTProtoSender | None] = [None] * LANES
        self._lane_locks = [asyncio.Lock() for _ in range(LANES)]
        self._uploading = 0
        self._lane_timer: asyncio.TimerHandle | None = None
        self.width, self._widen_at = FIRST_UPLOADS, 0.0
        self.opening: asyncio.Future | None = None  # while the saved session connects, calls wait for it
        self._closing: asyncio.Task | None = None

    # ------------------------------------------------------------ calls that survive bad weather

    def _narrow(self) -> None:
        """Telegram or the network pushes back: fewer pieces at once for a while. One narrowing per burst of errors."""
        now = time.monotonic()
        if now >= self._widen_at - WIDEN_EVERY + 2:
            self.width = max(LEAST_WIDTH, self.width // 2)
        self._widen_at = now + WIDEN_EVERY

    def _pace(self, took: float) -> None:
        """Keep the line full, but not with more than it sends in a few seconds."""
        if took > SLUGGISH:
            self.width = max(LEAST_WIDTH, self.width - 1)
        elif took < BRISK and self.width < PARALLEL_UPLOADS:
            now = time.monotonic()
            if now >= self._widen_at:
                self.width += 1
                if self._widen_at:  # Telegram asked to slow down lately
                    self._widen_at = now + 1 if now < self._widen_at + 60 else 0.0

    async def _call(self, make, tries: int = 4):
        """Run make() again after flood waits and network hiccups."""
        waited, attempt = 0.0, 0
        if self.opening:
            await asyncio.shield(self.opening)
        while True:
            while (pause := self._blocked_until - time.monotonic()) > 0:
                await asyncio.sleep(pause)
            try:
                return await make()
            except errors.FloodWaitError as e:
                self._narrow()
                waited += e.seconds
                if waited > MAX_FLOOD_WAIT:
                    raise OSError(f"Telegram asks to wait {e.seconds // 60} more minutes. Try again later.") from e
                self._blocked_until = max(self._blocked_until, time.monotonic() + e.seconds + 1)
                self.on_wait(e.seconds)
            except errors.FloodPremiumWaitError as e:  # not a FloodWaitError; the brake for accounts without Premium, for this piece only
                self._narrow()
                waited += e.seconds
                if waited > MAX_FLOOD_WAIT:
                    raise OSError(f"Telegram asks to wait {e.seconds // 60} more minutes. Try again later.") from e
                await asyncio.sleep(e.seconds + random.random())
            except DEAD_SESSION as e:
                raise SignedOut("Telegram ended this session.") from e
            except HICCUPS:
                self._narrow()
                attempt += 1
                if attempt >= tries:
                    raise
                await asyncio.sleep(min(attempt * attempt, 20))
                if not self.client.is_connected():
                    try:
                        await self.client.connect()
                    except HICCUPS:
                        pass

    # ------------------------------------------------------------ signing in

    async def connect(self) -> None:
        await self.client.connect()

    async def me(self) -> dict | None:
        """The signed-in user, or None when the session is not authorised."""
        try:
            u = await self.client.get_me()
        except DEAD_SESSION:
            return None
        return u and {"id": u.id, "name": utils.get_display_name(u), "username": u.username or "", "phone": u.phone or ""}

    @property
    def session(self) -> str:
        return self.client.session.save()

    async def qr(self, show) -> bool:
        """Show QR codes until one is scanned. Returns True when a two-step password is still needed."""
        login = await self.client.qr_login()
        while True:
            show(login.url, login.expires.timestamp())
            try:
                await login.wait()
                return False
            except errors.SessionPasswordNeededError:
                return True
            except TimeoutError:
                await login.recreate()

    async def send_code(self, phone: str) -> None:
        sent = await self.client.send_code_request(phone)
        self._phone = (phone, sent.phone_code_hash)

    async def enter_code(self, code: str) -> bool:
        """Returns True when a two-step password is still needed."""
        if not self._phone:
            raise ValueError("Ask for a code first.")
        try:
            await self.client.sign_in(self._phone[0], code, phone_code_hash=self._phone[1])
            return False
        except errors.SessionPasswordNeededError:
            return True

    async def enter_password(self, password: str) -> None:
        await self.client.sign_in(password=password)

    async def devices(self) -> list[dict]:
        """Everything signed in to this Telegram account, this app included."""
        got = await self._call(lambda: self.client(functions.account.GetAuthorizationsRequest()))
        return [{"id": str(a.hash), "current": bool(a.current), "app": f"{a.app_name} {a.app_version}".strip(),
                 "device": " ".join(x for x in (a.device_model, a.platform) if x), "where": a.country,
                 "active": a.date_active.timestamp()} for a in got.authorizations]

    async def end_device(self, device_id: str) -> None:
        try:
            await self._call(lambda: self.client(functions.account.ResetAuthorizationRequest(int(device_id))))
        except errors.FreshResetAuthorisationForbiddenError:
            raise ValueError("Telegram allows this only 24 hours after signing in here. Until then, use Telegram on your "
                             "phone: Settings, Devices.") from None
        except errors.HashInvalidError:
            raise ValueError("That device is no longer signed in.") from None

    def assume_hold(self, saved: dict) -> None:
        """Without internet: the main channel is the one we used last time."""
        self._peers["hold"] = types.InputPeerChannel(saved["id"], saved["hash"])

    async def sign_out(self) -> None:
        await self.client.log_out()

    async def close(self) -> None:
        if self._lane_timer:
            self._lane_timer.cancel()
        for task in self._locating.values():
            task.cancel()
        await self._close_lanes()
        await self.client.disconnect()

    # ------------------------------------------------------------ extra connections for uploads

    async def _open_lane(self) -> MTProtoSender:
        """Another connection to the account's own data centre, with the key we are signed in with."""
        c, s = self.client, self.client.session
        lane = MTProtoSender(s.auth_key, loggers=c._log, retries=2)
        try:
            async with asyncio.timeout(20):
                await lane.connect(c._connection(s.server_address, s.port, s.dc_id, loggers=c._log, proxy=c._proxy))
                hello = copy.copy(c._init_request)
                hello.query = functions.help.GetConfigRequest()
                await lane.send(functions.InvokeWithLayerRequest(LAYER, functions.InvokeWithoutUpdatesRequest(hello)))
        except BaseException:
            await lane.disconnect()
            raise
        return lane

    async def _send_piece(self, i: int, request):
        """Spread pieces over the lanes. Without a lane the main connection does the work."""
        n = i % LANES
        async with self._lane_locks[n]:
            lane = self._lanes[n]
            if lane is None or not lane.is_connected():
                self._lanes[n] = lane = None
                try:
                    self._lanes[n] = lane = await self._open_lane()
                except (*HICCUPS, errors.RPCError):
                    pass
        return await (lane.send(request) if lane else self.client(request))

    async def _close_lanes(self) -> None:
        lanes, self._lanes = [x for x in self._lanes if x], [None] * LANES
        await asyncio.gather(*(x.disconnect() for x in lanes), return_exceptions=True)

    def _rest_lanes(self) -> None:
        if not self._uploading:
            self._closing = asyncio.create_task(self._close_lanes())

    # ------------------------------------------------------------ chats

    async def open_hold(self, saved: dict | None) -> dict:
        """Find or create the main channel."""
        if saved:
            peer = types.InputPeerChannel(saved["id"], saved["hash"])
            try:
                await self._call(lambda: self.client(functions.channels.GetFullChannelRequest(peer)))
                self._peers["hold"] = peer
                return saved
            except (errors.ChannelInvalidError, errors.ChannelPrivateError):
                pass
        mine = [d.entity async for d in self.client.iter_dialogs()
                if isinstance(d.entity, types.Channel) and d.entity.creator and d.entity.broadcast and not d.entity.username]
        for ch in sorted(mine, key=lambda c: c.title != "VaultMesh"):
            full = await self._call(lambda ch=ch: self.client(functions.channels.GetFullChannelRequest(ch)))
            if is_hold(full.full_chat.about or ""):
                break
        else:
            ch = await self._create("VaultMesh", HOLD_MARK)
        self._peers["hold"] = utils.get_input_peer(ch)
        return {"id": ch.id, "hash": ch.access_hash}

    async def _create(self, title: str, mark: str):
        res = await self._call(lambda: self.client(functions.channels.CreateChannelRequest(
            title=title[:128], about=ABOUT + mark, broadcast=True)))
        return res.chats[0]

    async def _peer(self, chat: str):
        if chat == "me":
            return types.InputPeerSelf()
        if chat not in self._peers and chat != "hold":
            await self.chats()
        if chat not in self._peers:
            raise Gone("That chat is no longer in your account.")
        return self._peers[chat]

    async def chats(self) -> list[Chat]:
        hold = self._peers.get("hold")
        out = [Chat("me", "Saved Messages", "saved", True, True)]
        async for d in self.client.iter_dialogs():
            e = d.entity
            if isinstance(e, types.Channel) and not e.left:
                if hold and e.id == hold.channel_id:
                    continue
                key = f"c{e.id}"
                out.append(Chat(key, e.title, "group" if e.megagroup else "channel", bool(e.creator), not e.username))
            elif isinstance(e, types.Chat) and not (e.left or e.deactivated or e.migrated_to):
                key = f"g{e.id}"
                out.append(Chat(key, e.title, "group", bool(e.creator), True))
            else:
                continue
            self._peers[key] = utils.get_input_peer(e)
        return out

    async def create(self, title):
        ch = await self._create(title, FOLDER_MARK)
        self._peers[f"c{ch.id}"] = utils.get_input_peer(ch)
        return f"c{ch.id}"

    async def rename(self, chat, title):
        peer = await self._peer(chat)
        try:
            await self._call(lambda: self.client(functions.channels.EditTitleRequest(peer, title[:128])))
        except errors.ChatNotModifiedError:
            pass

    # ------------------------------------------------------------ writing

    async def put(self, chat, name, caption, size, chunks, progress=None):
        peer = await self._peer(chat)
        file_id = random.getrandbits(63)
        blocks = reblock(chunks, BLOCK)
        ready = deque()
        if size is None:  # small and big files use different calls: look ahead until we know
            held = 0
            async for b in blocks:
                ready.append(b)
                held += len(b[0])
                if b[1]:
                    size = held
                if b[1] or held > SMALL:
                    break
        big = size is None or size > SMALL
        total = -1 if size is None else -(-size // BLOCK)
        sent = count = received = 0
        flying: set[asyncio.Task] = set()

        async def send(i: int, data: bytes, total: int) -> None:
            nonlocal sent
            request = (functions.upload.SaveBigFilePartRequest(file_id, i, total, data) if big
                       else functions.upload.SaveFilePartRequest(file_id, i, data))
            began = time.monotonic()
            if total == 1:
                await self._call(lambda: self.client(request), tries=8)
            else:
                await self._call(lambda: self._send_piece(i, request), tries=8)
            self._pace(time.monotonic() - began)
            sent += len(data)
            if progress:
                progress(sent)

        async def land(limit: int) -> None:
            while len(flying) > limit:
                done, _ = await asyncio.wait(flying, return_when=asyncio.FIRST_COMPLETED)
                flying.difference_update(done)
                for t in done:
                    t.result()

        async def every():
            while ready:
                yield ready.popleft()
            async for b in blocks:
                yield b

        first = last_block = None
        self._uploading += 1
        if self._lane_timer:
            self._lane_timer.cancel()
        try:
            async for data, last in every():
                if count == 0:
                    first = data
                if last:
                    last_block = data
                received += len(data)
                if last and total == -1:
                    await land(0)  # the piece that states the total goes last
                    total = count + 1
                flying.add(asyncio.create_task(send(count, data, total)))
                count += 1
                await land(self.width - 1)
            await land(0)
        finally:
            for t in flying:
                t.cancel()
            self._uploading -= 1
            self._lane_timer = asyncio.get_running_loop().call_later(LANE_IDLE, self._rest_lanes)
        if size is not None and received != size:
            raise OSError(f"Upload stopped at {received} of {size} bytes")
        text = caption() if callable(caption) else caption
        handle = types.InputFileBig(file_id, count, name) if big else types.InputFile(file_id, count, name, "")
        msg = await self._call(lambda: self.client.send_file(
            peer, handle, caption=text[:1000], parse_mode=None, force_document=True, silent=True,
            attributes=[types.DocumentAttributeFilename(name)]))
        self._remember(chat, msg)
        # Reopening a just-saved file should not download its header or index again.
        if name != SNAPSHOT and first is not None:
            self.on_block((chat, msg.id, 0), first)
            if count > 1:
                self.on_block((chat, msg.id, count - 1), last_block)
        return msg.id

    async def delete(self, chat, ids):
        peer = await self._peer(chat)
        for i in range(0, len(ids), 100):
            await self._call(lambda i=i: self.client.delete_messages(peer, ids[i:i + 100]))
        for m in ids:
            self._media.pop((chat, m), None)

    async def forward(self, src, ids, dst):
        a, b = await self._peer(src), await self._peer(dst)
        got = await self._call(lambda: self.client.forward_messages(b, ids, a, drop_author=True, silent=True))
        return [m.id if m else None for m in got]

    async def pin(self, msg):
        peer = await self._peer("hold")
        notice = await self._call(lambda: self.client.pin_message(peer, msg, notify=False))
        if notice is not None:  # every pin leaves a service message; do not let them pile up
            await self.delete("hold", [notice.id])

    # ------------------------------------------------------------ reading

    def _remember(self, chat: str, msg) -> None:
        self._media[chat, msg.id] = (msg.media, time.monotonic())
        while len(self._media) > 5000:
            self._media.popitem(last=False)

    async def _lookup(self, chat: str, msg: int):
        peer = await self._peer(chat)
        m = await self._call(lambda: self.client.get_messages(peer, ids=msg))
        if m is None or not isinstance(m.media, types.MessageMediaDocument | types.MessageMediaPhoto):
            raise Gone(f"Message {msg} was deleted on Telegram.")
        self._remember(chat, m)
        return m.media

    async def _locate(self, chat: str, msg: int):
        key = chat, msg
        hit = self._media.get(key)
        if hit and time.monotonic() - hit[1] < LOCATION_TTL:
            return hit[0]
        if key not in self._locating:
            def finished(task):
                self._locating.pop(key, None)
                if not task.cancelled():
                    task.exception()
            task = self._locating[key] = asyncio.create_task(self._lookup(chat, msg))
            task.add_done_callback(finished)
        return await asyncio.shield(self._locating[key])

    async def block(self, chat, msg, index):
        media = None

        async def once() -> bytes:
            nonlocal media
            media = await self._locate(chat, msg)
            it = self.client.iter_download(media, offset=index * BLOCK, request_size=BLOCK, limit=1)
            try:
                async for data in it:
                    return bytes(data)
                return b""
            finally:
                await it.close()

        async with self._downloads:
            try:
                return await self._call(once)
            except (errors.FileReferenceExpiredError, errors.FileReferenceInvalidError, errors.FilerefUpgradeNeededError):
                hit = self._media.get((chat, msg))
                if hit and hit[0] is media:  # another block may already have refreshed it
                    del self._media[chat, msg]
                return await self._call(once)

    async def exists(self, chat, ids):
        peer = await self._peer(chat)
        got = await self._call(lambda: self.client.get_messages(peer, ids=ids))
        for m in got:
            if m and isinstance(m.media, types.MessageMediaDocument | types.MessageMediaPhoto):
                self._remember(chat, m)
        return {m.id for m in got if m is not None and m.media is not None}

    async def media(self, chat, after, only_files=False):
        peer = await self._peer(chat)
        filters = [types.InputMessagesFilterPhotoVideo(), types.InputMessagesFilterDocument(),
                   types.InputMessagesFilterMusic()] if only_files else [None]
        seen: set[int] = set()
        for f in filters:
            async for msg in self.client.iter_messages(peer, min_id=after, filter=f, wait_time=1):
                if msg.id in seen or not msg.media:
                    continue
                seen.add(msg.id)
                if info := describe(msg, only_files):
                    self._remember(chat, msg)
                    yield info

    async def snapshots(self, after):
        """Snapshot messages newer than `after`. History first: Telegram's search index lags."""
        peer = await self._peer("hold")
        found: set[int] = set()
        history, pinned = await asyncio.gather(
            self._call(lambda: self.client.get_messages(peer, limit=40)),
            self._call(lambda: self.client.get_messages(peer, limit=20, filter=types.InputMessagesFilterPinned())))
        for messages in (history, pinned):
            for m in messages:
                if isinstance(getattr(m, "media", None), types.MessageMediaDocument | types.MessageMediaPhoto):
                    self._remember("hold", m)
                if m.file and m.file.name == SNAPSHOT and m.id > after:
                    found.add(m.id)
        return sorted(found)
