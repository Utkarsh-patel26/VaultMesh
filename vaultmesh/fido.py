"""CTAP2 hmac-secret wrapping: a security key gives back the same secret for the same salt, and only when touched.

`register` and `unlock` talk to a device directly. Windows lets only administrators do that, so there `WindowsKey` asks the
system instead. Both make the same records."""

import hashlib
import os
import sys

_RP = "vaultmesh.local"
_EXT = "hmac-secret"


def _check(auth):
    if auth.rp_id_hash != hashlib.sha256(_RP.encode()).digest() or not auth.is_user_present():
        raise PermissionError("Verify the device and touch it to approve")


def _box(ctap, credential, salt):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from fido2.ctap2.pin import ClientPin, PinProtocolV1, PinProtocolV2

    proto = PinProtocolV2() if 2 in ctap.info.pin_uv_protocols else PinProtocolV1()
    reply = ctap.client_pin(proto.VERSION, ClientPin.CMD.GET_KEY_AGREEMENT)
    public, shared = proto.encapsulate(reply[ClientPin.RESULT.KEY_AGREEMENT])
    encrypted = proto.encrypt(shared, salt)
    ext = {1: public, 2: encrypted, 3: proto.authenticate(shared, encrypted), 4: proto.VERSION}
    challenge = os.urandom(32)
    result = ctap.get_assertion(_RP, challenge, [{"type": "public-key", "id": credential.credential_id}],
                                extensions={_EXT: ext}, options={"up": True})
    _check(result.auth_data)
    result.verify(challenge, credential.public_key)
    value = (result.auth_data.extensions or {}).get(_EXT)
    if not value:
        raise PermissionError("This device did not return hmac-secret")
    output = proto.decrypt(shared, value)
    if len(output) != 32:
        raise ValueError("Unexpected authenticator response")
    return AESGCM(output)


def register(device, secret):
    from fido2.ctap2 import Ctap2

    ctap = Ctap2(device)
    if _EXT not in ctap.info.extensions:
        raise ValueError("Choose a device supporting hmac-secret")
    made = ctap.make_credential(os.urandom(32), {"id": _RP, "name": "VaultMesh"},
                                {"id": os.urandom(32), "name": "VaultMesh", "displayName": "VaultMesh"},
                                [{"type": "public-key", "alg": -7}], extensions={_EXT: True})
    _check(made.auth_data)
    credential = made.auth_data.credential_data
    if not credential or not (made.auth_data.extensions or {}).get(_EXT):
        raise PermissionError("The device did not enable hmac-secret")
    salt, nonce = os.urandom(32), os.urandom(12)
    wrapped = _box(ctap, credential, salt).encrypt(nonce, secret, b"VMF1" + credential)
    return dict(version=1, credential=credential.hex(), salt=salt.hex(), wrapped=(nonce + wrapped).hex())


def unlock(device, records):
    from fido2.ctap import CtapError
    from fido2.ctap2 import Ctap2
    from fido2.webauthn import AttestedCredentialData

    ctap = Ctap2(device)
    for row in records:
        if row["version"] != 1:
            continue
        credential = AttestedCredentialData(bytes.fromhex(row["credential"]))
        data = bytes.fromhex(row["wrapped"])
        try:
            box = _box(ctap, credential, bytes.fromhex(row["salt"]))
        except CtapError as exc:
            if exc.code == CtapError.ERR.NO_CREDENTIALS:
                continue
            raise
        return box.decrypt(data[:12], data[12:], b"VMF1" + credential)
    raise PermissionError("Use a registered security key")


class WindowsKey:
    """The same through the Windows security key window."""

    def __init__(self, client=None):
        if client is None:
            from fido2.client import DefaultClientDataCollector
            from fido2.client.windows import WindowsClient

            client = WindowsClient(DefaultClientDataCollector(f"https://{_RP}"), allow_hmac_secret=True)
        self.client = client

    def _box(self, credentials, salt):
        """The credential that answered, and the box its secret opens."""
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        found = self.client.get_assertion({
            "rpId": _RP, "challenge": os.urandom(32), "timeout": 60000, "userVerification": "discouraged",
            "allowCredentials": [{"type": "public-key", "id": c.credential_id} for c in credentials],
            "extensions": {"hmacGetSecret": {"salt1": salt}}})
        answer = found.get_response(0)
        used = next((c for c in credentials if c.credential_id == bytes(answer.raw_id)), None)
        if used is None:
            raise PermissionError("Use a registered security key")
        data = answer.response
        _check(data.authenticator_data)
        used.public_key.verify(bytes(data.authenticator_data) + data.client_data.hash, data.signature)
        out = answer.client_extension_results.get("hmacGetSecret")
        output = out and out["output1"]
        if not output:
            raise PermissionError("This device did not return hmac-secret")
        if isinstance(output, str):
            from fido2.utils import websafe_decode

            output = websafe_decode(output)
        if len(output) != 32:
            raise ValueError("Unexpected authenticator response")
        return used, AESGCM(output)

    def register(self, secret):
        made = self.client.make_credential({
            "rp": {"id": _RP, "name": "VaultMesh"}, "user": {"id": os.urandom(32), "name": "VaultMesh", "displayName": "VaultMesh"},
            "challenge": os.urandom(32), "pubKeyCredParams": [{"type": "public-key", "alg": -7}], "timeout": 60000,
            "authenticatorSelection": {"authenticatorAttachment": "cross-platform", "userVerification": "discouraged", "residentKey": "discouraged"},
            "extensions": {"hmacCreateSecret": True}})
        auth = made.response.attestation_object.auth_data
        _check(auth)
        credential = auth.credential_data
        if not credential or not made.client_extension_results.get("hmacCreateSecret"):
            raise ValueError("Choose a device supporting hmac-secret")
        salt, nonce = os.urandom(32), os.urandom(12)
        _, box = self._box([credential], salt)
        return dict(version=1, credential=credential.hex(), salt=salt.hex(), wrapped=(nonce + box.encrypt(nonce, secret, b"VMF1" + credential)).hex())

    def unlock(self, records):
        from cryptography.exceptions import InvalidTag
        from fido2.webauthn import AttestedCredentialData

        rows = [(AttestedCredentialData(bytes.fromhex(r["credential"])), r) for r in records if r["version"] == 1]
        used = None
        if len(rows) > 1:  # which key is it? The salt is of no use yet
            used, _ = self._box([c for c, _ in rows], bytes(32))
        for credential, row in rows:
            if used is not None and credential.credential_id != used.credential_id:
                continue
            _, box = self._box([credential], bytes.fromhex(row["salt"]))
            data = bytes.fromhex(row["wrapped"])
            try:
                return box.decrypt(data[:12], data[12:], b"VMF1" + credential)
            except InvalidTag:
                raise PermissionError("The security key gave another answer than when it was added. If it got a PIN since, add it again.") from None
        raise PermissionError("Use a registered security key")


def _device():
    from fido2.hid import CtapHidDevice

    found = list(CtapHidDevice.list_devices())
    if len(found) != 1:
        raise ValueError("Plug in one security key and leave only that one." if found else "No security key is plugged in.")
    return found[0]


def _windows():
    if sys.platform != "win32":
        return False
    from fido2.client.windows import WindowsClient

    return WindowsClient.is_available()


def _plainly(work):
    from fido2.client import ClientError
    from fido2.ctap import CtapError

    try:
        return work()
    except (ClientError, CtapError) as exc:
        raise PermissionError("The security key was not used. Plug it in, and touch it when it blinks.") from exc


def enroll(secret):
    return _plainly(lambda: WindowsKey().register(secret) if _windows() else register(_device(), secret))


def open_with(records):
    return _plainly(lambda: WindowsKey().unlock(records) if _windows() else unlock(_device(), records))
