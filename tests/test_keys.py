"""Folders with their own passphrase, and other ways into the vault."""

import hashlib
import hmac
import os

import pytest
from conftest import read, stream

from vaultmesh import fido, hello, sealing
from vaultmesh.cargo import Locked

PASS, OTHER = "long enough", "folder secret"
BIG = os.urandom(1_300_000)


async def put(e, path, data):
    return await e.receive(path, stream(data), len(data))


def stored_keys(e, path):
    return {p.get("k", "") if "s" in p else "" for p in e.manifest.need(path).parts}


@pytest.mark.parametrize("vault", [False, True])
async def test_a_folder_with_its_own_passphrase(boat, vault):
    a, b = await boat("a"), await boat("b")
    if vault:
        await a.vault_create(PASS)
    await put(a, "/Private/deep/a.bin", BIG)
    await put(a, "/open.bin", BIG)  # the same contents outside stay as they are
    await put(a, "/Private/b.txt", b"old text " * 100)
    before = stored_keys(a, "/open.bin")
    recovery = await a.keys.protect("/Private", OTHER)
    folder = a.manifest.need("/Private").id
    key = a.manifest.shared(f"vault:{folder}")["id"]
    await a.reseal()
    assert stored_keys(a, "/Private/deep/a.bin") == stored_keys(a, "/Private/b.txt") == {key} and stored_keys(a, "/open.bin") == before
    n = await put(a, "/Private/new.txt", b"new")
    assert stored_keys(a, "/Private/new.txt") == {key}
    a.keys.lock(folder)
    for path in ("/Private/deep/a.bin", "/Private/new.txt"):
        with pytest.raises(Locked):
            await read(a, path)
    with pytest.raises(Locked):
        await put(a, "/Private/more.txt", b"x")
    with pytest.raises(Locked):
        a.keys.shelf(n)
    assert not a.transfers and await read(a, "/open.bin") == BIG
    a.manifest.copy("/Private/new.txt", "/outside.txt")
    assert not a.keys.due()  # nothing can be done while it is locked, and nothing is tried

    await a.exchange()  # another computer needs the passphrase too
    await b.pull()
    if vault:
        await b.vault_unlock(PASS)
        await b.pull()
    with pytest.raises(Locked):
        await read(b, "/Private/deep/a.bin")
    with pytest.raises(sealing.WrongPassphrase):
        await b.keys.unlock(folder, "wrong pass")
    await b.keys.unlock(folder, recovery)
    assert await read(b, "/Private/deep/a.bin") == BIG

    await a.keys.unlock(folder, OTHER)
    await a.keys.change(folder, OTHER, "a new secret")
    a.keys.lock()
    with pytest.raises(sealing.WrongPassphrase):
        await a.keys.unlock(folder, OTHER)
    a.manifest.move("/Private/b.txt", "/b.txt")  # leaves the folder: opens like everything else once it is sealed again
    await a.keys.unlock(folder, "a new secret")
    await a.reseal()
    assert stored_keys(a, "/b.txt") == stored_keys(a, "/outside.txt") == before
    await a.keys.unprotect(folder, "a new secret")
    await a.reseal()
    assert a.manifest.shared(f"vault:{folder}") is None and not a.keys.open
    assert stored_keys(a, "/Private/deep/a.bin") == before
    a.cache.clear()
    assert await read(a, "/Private/deep/a.bin") == BIG and await read(a, "/Private/new.txt") == b"new"


async def test_folders_cannot_be_nested_and_lock_themselves(boat):
    e = await boat()
    await put(e, "/A/B/x", b"x")
    await e.keys.protect("/A/B", OTHER)
    for path in ("/A", "/A/B", "/", "/A/B/x"):
        with pytest.raises(ValueError):
            await e.keys.protect(path, OTHER)
    with pytest.raises(ValueError):
        await e.keys.protect("/A", "short")
    e.touched -= 29 * 60
    e.keys.tend()
    assert e.keys.open
    e.touched -= 2 * 60
    e.keys.tend()
    assert not e.keys.open


async def test_what_was_read_from_a_protected_folder_is_forgotten(boat):
    e = await boat()
    e.config.update(read_files=True)
    n = await put(e, "/P/note.txt", b"the password is walrus")
    await e.library.tend()
    assert [x.id for x in e.manifest.search("text:walrus")] == [n.id]
    e.shelf.put("thumb:" + e._seen(n), "x")
    await e.keys.protect("/P", OTHER)
    assert not e.manifest.search("text:walrus") and e.shelf.get("thumb:" + e._seen(n)) is None
    await e.reseal()
    await e.library.tend()
    assert not e.manifest.search("text:walrus")


async def test_locking_the_vault_locks_folders(boat):
    e = await boat()
    await e.vault_create(PASS)
    await put(e, "/P/x", b"x")
    await e.keys.protect("/P", OTHER)
    await e.reseal()
    await e.vault_lock()
    assert not e.keys.open
    await e.vault_unlock(PASS)
    with pytest.raises(Locked):
        await read(e, "/P/x")


class Hello:
    def __init__(self):
        self.material, self.allow = os.urandom(32), True

    async def available(self):
        return True

    async def sign(self, data, create):
        if not self.allow:
            raise PermissionError("Windows Hello approval was not granted")
        return hmac.digest(self.material, data, "sha256")


async def test_windows_hello(boat, monkeypatch):
    device = Hello()
    monkeypatch.setattr(hello, "_Windows", lambda: device)
    monkeypatch.setattr(hello.sys, "platform", "win32")
    e = await boat()
    await e.keys.look()
    with pytest.raises(ValueError):
        await e.keys.hello_on()  # no vault yet
    await e.vault_create(PASS)
    await e.keys.hello_on()
    assert e.keys.view()["hello"] == "on" and e.config["master_key"] not in str(e.config["hello"])
    await e.vault_lock()
    device.allow = False
    with pytest.raises(PermissionError):
        await e.keys.hello_open()
    assert e.locked
    device.allow = True
    await e.keys.hello_open()
    assert not e.locked
    await e.vault_rotate(PASS)
    await e.vault_lock()
    with pytest.raises(ValueError, match="new key"):
        await e.keys.hello_open()


async def test_a_security_key_opens_every_computer(boat, monkeypatch):
    seed, there = os.urandom(32), True

    def box(salt):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        if not there:
            raise PermissionError("The security key was not used.")
        return AESGCM(hmac.digest(seed, salt, "sha256"))
    monkeypatch.setattr(fido, "enroll", lambda s: {"version": 1, "credential": "00", "salt": "11" * 32, "wrapped": box(bytes([17] * 32)).encrypt(bytes(12), s, b"").hex()})
    monkeypatch.setattr(fido, "open_with", lambda rows: box(bytes.fromhex(rows[0]["salt"])).decrypt(bytes(12), bytes.fromhex(rows[0]["wrapped"]), b""))
    a, b = await boat("a"), await boat("b")
    await a.vault_create(PASS)
    await a.keys.fido_add("Blue key")
    await a.vault_change(PASS, "another one")  # keeps it
    await put(a, "/x", b"x")
    await a.exchange()
    await b.pull()
    assert b.locked and [k["name"] for k in b.keys.view()["fido"]] == ["Blue key"]
    there = False
    with pytest.raises(PermissionError):
        await b.keys.fido_open()
    there = True
    await b.keys.fido_open()
    await b.exchange()
    assert await read(b, "/x") == b"x"
    b.keys.fido_drop(b.keys.view()["fido"][0]["id"])
    with pytest.raises(ValueError):
        await b.keys.fido_open()




def windows(keys):
    """Behaves like the client for the Windows window, with real signatures, for authenticators that are plugged in."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from fido2.cose import ES256
    from fido2.webauthn import AttestedCredentialData, AuthenticatorData, CollectedClientData

    class Bag:
        def __init__(self, **k):
            self.__dict__.update(k)

    class Client:
        def make_credential(self, o):
            signer, ident, seed = ec.generate_private_key(ec.SECP256R1()), os.urandom(16), os.urandom(32)
            keys.append((ident, signer, seed))
            cred = AttestedCredentialData.create(bytes(16), ident, ES256.from_cryptography_key(signer.public_key()))
            auth = AuthenticatorData.create(hashlib.sha256(o["rp"]["id"].encode()).digest(), 0x41, 0, cred)
            return Bag(response=Bag(attestation_object=Bag(auth_data=auth)), client_extension_results={"hmacCreateSecret": True})

        def get_assertion(self, o):
            allowed = [c["id"] for c in o["allowCredentials"]]
            ident, signer, seed = next(k for k in keys if k[0] in allowed)
            data = CollectedClientData.create("webauthn.get", o["challenge"], "https://vaultmesh.local")
            auth = AuthenticatorData.create(hashlib.sha256(o["rpId"].encode()).digest(), 0x01, 1)
            out = hmac.digest(seed, o["extensions"]["hmacGetSecret"]["salt1"], "sha256")
            answer = Bag(raw_id=ident, client_extension_results={"hmacGetSecret": {"output1": out}},
                         response=Bag(authenticator_data=auth, client_data=data, signature=signer.sign(auth + data.hash, ec.ECDSA(hashes.SHA256()))))
            return Bag(get_response=lambda i: answer)
    return Client()


def test_security_keys_through_windows():
    pytest.importorskip("fido2")
    plugged = []
    key, one, two = fido.WindowsKey(windows(plugged)), os.urandom(32), os.urandom(32)
    rows = [key.register(one), key.register(two)]
    first, second = plugged
    assert one.hex() not in str(rows)
    plugged[:] = [second]
    assert key.unlock(rows) == two
    plugged[:] = [first]
    assert key.unlock(rows) == one and key.unlock(rows[:1]) == one
    plugged[:] = [(first[0], first[1], os.urandom(32))]
    with pytest.raises(PermissionError):
        key.unlock(rows)
