"""Small signed notifications with an explicit payload allowlist."""

import asyncio
import hmac
import ipaddress
import json
from urllib.parse import urlsplit

import aiohttp

EVENTS = {"upload", "download", "delete", "rename", "backup", "sync", "error", "restore", "verify"}


def _allowed(url):
    parsed = urlsplit(url)
    if not parsed.hostname or parsed.username is not None or parsed.fragment or "\\" in url:
        return False
    if parsed.scheme == "https":
        return True
    try:
        return parsed.scheme == "http" and ipaddress.ip_address(parsed.hostname).is_loopback
    except ValueError:
        return False


def payload(event, names=False):
    kind = event.get("event", event.get("type"))
    data = {"event": kind if kind in EVENTS else "other"}
    for field in ("bytes", "count", "at", "ok"):
        if type(event.get(field)) in (int, float, bool):
            data[field] = event[field]
    if names:
        for field in ("name", "path", "old_name", "new_name"):
            if isinstance(event.get(field), str):
                data[field] = event[field]
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


async def _deliver(client, event, hook, sleep):
    url = hook["url"]
    if not _allowed(url):
        raise ValueError("Use HTTPS or a loopback IP")
    body = payload(event, hook.get("names") is True)
    signature = hmac.digest(hook["secret"](), body, "sha256").hex()
    headers = {"Content-Type": "application/json", "X-VaultMesh-Signature": "sha256=" + signature}
    for attempt in range(3):
        if attempt:
            await sleep(2 ** (attempt - 1))
        try:
            async with client.post(url, data=body, headers=headers, allow_redirects=False) as response:
                if 200 <= response.status < 300:
                    return True
                if response.status not in (408, 429) and response.status < 500:
                    break
        except (aiohttp.ClientError, TimeoutError):
            continue
    return False


async def send(event, hooks, sleep=asyncio.sleep):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4),
                                     cookie_jar=aiohttp.DummyCookieJar()) as client:
        return [await _deliver(client, event, hook, sleep) for hook in hooks]
