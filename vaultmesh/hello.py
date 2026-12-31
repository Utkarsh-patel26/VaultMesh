"""Windows Hello key-bound wrapping. Keep a separate recovery method."""

import os
import sys


class Unavailable(RuntimeError):
    pass


class _Windows:
    async def available(self):
        from winrt.windows.security.credentials import KeyCredentialManager

        return await KeyCredentialManager.is_supported_async()

    async def sign(self, data, create):
        from winrt.windows.security.credentials import (
            KeyCredentialCreationOption,
            KeyCredentialManager,
            KeyCredentialStatus,
        )
        from winrt.windows.security.cryptography import CryptographicBuffer

        name = "VaultMesh.LocalWrap.v1"
        opened = await KeyCredentialManager.open_async(name)
        if create and opened.status == KeyCredentialStatus.NOT_FOUND:
            opened = await KeyCredentialManager.request_create_async(name, KeyCredentialCreationOption.FAIL_IF_EXISTS)
        if opened.status != KeyCredentialStatus.SUCCESS:
            raise PermissionError("Windows Hello could not open the credential")
        result = await opened.credential.request_sign_async(CryptographicBuffer.create_from_byte_array(data))
        if result.status != KeyCredentialStatus.SUCCESS:
            raise PermissionError("Windows Hello approval was not granted")
        return bytes(CryptographicBuffer.copy_to_byte_array(result.result))


async def available(backend=None):
    if backend is None and sys.platform != "win32":
        return None
    try:
        return bool(await (backend or _Windows()).available())
    except (ImportError, OSError, RuntimeError):
        return None


async def _proof(backend, data, create):
    if not await available(backend):
        raise Unavailable("Set up Windows Hello and install the Windows Runtime projections")
    signature = await (backend or _Windows()).sign(data, create)
    if not signature:
        raise PermissionError("Windows Hello approval was not granted")
    return signature


async def consent(backend=None):
    try:
        await _proof(backend, b"VaultMesh consent v1" + os.urandom(32), True)
        return True
    except PermissionError:
        return False


async def _box(backend, salt, create):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    proof = await _proof(backend, b"VaultMesh local wrap v1" + salt, create)
    return AESGCM(HKDF(hashes.SHA256(), 32, salt, b"vm-hello-v1").derive(proof))


async def protect(secret, backend=None):
    if len(secret) > 4096:
        raise ValueError("Use a small secret")
    salt, nonce = os.urandom(32), os.urandom(12)
    box = await _box(backend, salt, True)
    return b"VH1" + salt + nonce + box.encrypt(nonce, secret, b"VH1")


async def unprotect(record, backend=None):
    if not record.startswith(b"VH1") or not 63 <= len(record) <= 4159:
        raise ValueError("Invalid Windows Hello record")
    box = await _box(backend, record[3:35], False)
    return box.decrypt(record[35:47], record[47:], b"VH1")
