"""CTAP2 hmac-secret wrapping for a caller-selected device. No device enumeration."""

import hashlib
import os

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
