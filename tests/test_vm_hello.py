import hmac
import os

import pytest
from cryptography.exceptions import InvalidTag

from vaultmesh import hello


class Fake:
    allow = True

    def __init__(self):
        self.material = os.urandom(32)

    async def available(self):
        return True

    async def sign(self, data, create):
        if not self.allow:
            raise PermissionError
        return hmac.digest(self.material, data, "sha256")


async def test_wrap():
    device = Fake()
    assert await hello.consent(device)
    value = os.urandom(32)
    record = await hello.protect(value, device)
    assert hmac.compare_digest(await hello.unprotect(record, device), value)
    with pytest.raises(InvalidTag):
        await hello.unprotect(record, Fake())
    device.allow = False
    assert not await hello.consent(device)
    with pytest.raises(PermissionError):
        await hello.unprotect(record, device)


async def test_platform(monkeypatch):
    monkeypatch.setattr(hello.sys, "platform", "other")
    assert await hello.available() is None
    with pytest.raises(hello.Unavailable):
        await hello.consent()
