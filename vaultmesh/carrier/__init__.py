"""Where bytes live. A carrier stores opaque files as numbered messages in named chats.

Chats are short strings: "hold" (VaultMesh's main channel), "c123" (channel), "g123" (group) and
"me" (Saved Messages). Carriers never see plaintext of sealed files and know nothing about folders.
"""

import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Protocol

# The short codes #stow, .stow and STOW are part of what is stored. Changing them would make existing files unrecognisable.
MARK = "#stow"                      # ends the caption of every message VaultMesh sends
HOLD_MARK = "#vaultmesh-hold"       # in the description of the main channel
FOLDER_MARK = "#vaultmesh-folder"   # in the description of folder channels
SNAPSHOT = "manifest.stow"


def is_hold(about: str) -> bool:
    """Whether this describes a main channel, whatever the app was called when it was made."""
    return bool(re.search(r"#\w+-hold\b", about))


class Gone(Exception):
    """The message was deleted on Telegram."""


class SignedOut(Exception):
    """The session is no longer valid."""


@dataclass(slots=True)
class Media:
    id: int
    name: str
    size: int
    mime: str
    date: float
    caption: str


@dataclass(slots=True)
class Chat:
    chat: str
    title: str
    kind: str       # saved | channel | group
    mine: bool
    private: bool


class Carrier(Protocol):
    # `caption` may be a function; it is called once, after the last byte was read.
    async def put(self, chat: str, name: str, caption: str | Callable[[], str], size: int | None, chunks: AsyncIterator[bytes],
                  progress: Callable[[int], None] | None = None) -> int: ...
    async def block(self, chat: str, msg: int, index: int) -> bytes: ...
    async def delete(self, chat: str, ids: list[int]) -> None: ...
    async def forward(self, src: str, ids: list[int], dst: str) -> list[int | None]: ...
    async def exists(self, chat: str, ids: list[int]) -> set[int]: ...
    async def chats(self) -> list[Chat]: ...
    async def create(self, title: str) -> str: ...
    async def rename(self, chat: str, title: str) -> None: ...
    def media(self, chat: str, after: int, only_files: bool = False) -> AsyncIterator[Media]: ...
    async def snapshots(self, after: int) -> list[int]: ...
    async def pin(self, msg: int) -> None: ...
    async def devices(self) -> list[dict]: ...
    async def end_device(self, device_id: str) -> None: ...
    async def close(self) -> None: ...


async def reblock(chunks: AsyncIterator[bytes], size: int) -> AsyncIterator[tuple[bytes, bool]]:
    """Regroup a byte stream into blocks of `size`, flagging the last one. An empty stream yields nothing."""
    buf: bytes | bytearray = bytearray()
    async for c in chunks:
        if not c:
            continue
        if len(buf) == size:
            yield bytes(buf), False
            buf = bytearray()
        if not buf and len(c) == size:
            # Keep one whole block until we know whether it is the last one.
            buf = c
            continue
        buf += c
        while len(buf) > size:
            yield bytes(memoryview(buf)[:size]), False
            del buf[:size]
    if buf:
        yield bytes(buf), True
