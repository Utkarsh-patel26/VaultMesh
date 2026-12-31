import hashlib
import hmac
import os

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from vaultmesh import fido

pytest.importorskip("fido2")


class Authenticator:
    capabilities = 4

    def __init__(self, version):
        self.version = version
        self.agreement = ec.generate_private_key(ec.SECP256R1())
        self.signer = ec.generate_private_key(ec.SECP256R1())
        self.ident = os.urandom(16)
        self.seed = os.urandom(32)

    def call(self, command, data, *args, **kwargs):
        from fido2 import cbor
        from fido2.cose import ES256
        from fido2.ctap2.pin import PinProtocolV1, PinProtocolV2
        from fido2.webauthn import AttestedCredentialData, AuthenticatorData

        op = data[0]
        params = cbor.decode(data[1:]) if len(data) > 1 else {}
        ext = "hmac-secret"
        if op == 4:
            result = {1: ["FIDO_2_0"], 2: [ext], 3: bytes(16), 6: [self.version]}
        elif op == 6:
            result = {1: dict(ES256.from_cryptography_key(self.agreement.public_key())) | {3: -25}}
        elif op == 1:
            assert params[6][ext]
            public = ES256.from_cryptography_key(self.signer.public_key())
            cred = AttestedCredentialData.create(bytes(16), self.ident, public)
            rp = hashlib.sha256(params[2]["id"].encode()).digest()
            result = {1: "none", 2: AuthenticatorData.create(rp, 193, 0, cred, {ext: True}), 3: {}}
        else:
            assert op == 2
            if params[3][0]["id"] != self.ident:
                return b"\x2e"
            fields = params[4][ext]
            proto = PinProtocolV2() if self.version == 2 else PinProtocolV1()
            assert fields[4] == self.version
            peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b"\x04" + fields[1][-2] + fields[1][-3])
            shared = proto.kdf(self.agreement.exchange(ec.ECDH(), peer))
            assert hmac.compare_digest(fields[3], proto.authenticate(shared, fields[2]))
            salt = proto.decrypt(shared, fields[2])
            output = proto.encrypt(shared, hmac.digest(self.seed, salt, "sha256"))
            rp = hashlib.sha256(params[1].encode()).digest()
            auth = AuthenticatorData.create(rp, 129, 1, extensions={ext: output})
            result = {1: params[3][0], 2: auth, 3: self.signer.sign(auth + params[2], ec.ECDSA(hashes.SHA256()))}
        return b"\0" + cbor.encode(result)


def test_several():
    devices = [Authenticator(1), Authenticator(2)]
    value = os.urandom(32)
    rows = [fido.register(device, value) for device in devices]
    for device in devices:
        assert hmac.compare_digest(fido.unlock(device, rows), value)
    with pytest.raises(PermissionError):
        fido.unlock(Authenticator(2), rows)
    rows[0]["wrapped"] = rows[0]["wrapped"][:-2] + "0000"
    with pytest.raises(InvalidTag):
        fido.unlock(devices[0], rows)
