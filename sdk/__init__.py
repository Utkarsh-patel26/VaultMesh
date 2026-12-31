"""Async client for the loopback bearer API."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal, TypedDict

import aiohttp

Action = Literal["mkdir", "move", "copy", "delete", "restore", "revert", "sync", "backup-now",
                 "verify", "pause", "priority"]


class Row(TypedDict):
    id: str
    name: str
    path: str
    dir: bool
    size: int
    mtime: float


class ApiError(Exception):
    def __init__(self, status: int):
        self.status = status
        super().__init__(f"VaultMesh returned HTTP {status}")


class Client:
    def __init__(self, port: int, credential: Callable[[], str]):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("Invalid port")
        self._url = f"http://127.0.0.1:{port}/api/"
        self._credential = credential

    async def _call(self, method: str, route: str, *, byte_range: str = "", **kwargs: Any) -> Any:
        headers = {"Authorization": "Bearer " + self._credential()}
        if byte_range:
            headers["Range"] = byte_range
        async with aiohttp.ClientSession() as client, client.request(
            method, self._url + route, headers=headers, allow_redirects=False, **kwargs
        ) as response:
            if not 200 <= response.status < 300:
                raise ApiError(response.status)
            if route == "file" and method == "GET":
                return await response.read()
            if route == "metrics":
                return await response.text()
            return await response.json()

    async def list(self, path: str = "/", *, query: str = "", trash: bool = False) -> list[Row]:
        params = {"q": query} if query else {"trash": "1"} if trash else {"path": path}
        return (await self._call("GET", "list", params=params))["rows"]

    async def read(self, path: str, byte_range: str = "") -> bytes:
        return await self._call("GET", "file", params={"path": path}, byte_range=byte_range)

    async def write(self, path: str, data: bytes, *, keep: bool = False) -> Row:
        params = {"path": path}
        if keep:
            params["keep"] = "1"
        return await self._call("PUT", "file", params=params, data=data)

    async def state(self) -> dict:
        return await self._call("GET", "state")

    async def health(self) -> dict:
        return await self._call("GET", "health")

    async def document(self, path: str) -> dict:
        return await self._call("GET", "document", params={"path": path})

    async def versions(self, node: str) -> list[dict]:
        return await self._call("GET", "versions", params={"id": node})

    async def metrics(self) -> str:
        return await self._call("GET", "metrics")

    async def action(self, name: Action, **fields: Any) -> Any:
        return await self._call("POST", "do/" + name, json=fields)
