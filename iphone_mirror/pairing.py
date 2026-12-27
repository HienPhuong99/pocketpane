"""AirPlay legacy pairing (pair-setup, with or without a code, and pair-verify) as used for screen mirroring."""
import hashlib
import hmac
import logging
import secrets

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

log = logging.getLogger(__name__)

_RAW = serialization.Encoding.Raw
_RAWPUB = serialization.PublicFormat.Raw


# the 2048-bit group of RFC 5054
SRP_N = int(
    "AC6BDB41324A9A9BF166DE5E1389582FAF72B6651987EE07FC3192943DB56050A37329CBB4A099ED8193E0757767A13D"
    "D52312AB4B03310DCD7F48A9DA04FD50E8083969EDB767B0CF6095179A163AB3661A05FBD5FAAAE82918A9962F0B93B8"
    "55F97993EC975EEAA80D740ADBF4FF747359D041D5C33EA71D281E446B14773BCA97B43A23FB801676BD207A436C6481"
    "F1D2B9078717461A5B9D32E688F87748544523B524B0D57D5EA77A2775D2ECFA032CFBDBF52FB3786160279004E57AE6"
    "AF874E7303CE53299CCC041C7BC308D82A5698F3A8D0C38271AE35F8E9DBFBB694B5C803D89F7AE435DE236D525F5475"
    "9B65E372FCD68EF20FA7111F9E4AFF73", 16)
SRP_G = 2


def _pub_bytes(pub) -> bytes:
    return pub.public_bytes(_RAW, _RAWPUB)


class ServerIdentity:
    """Long-lived Ed25519 key of the receiver (advertised as "pk")."""

    def __init__(self, seed_hex: str):
        self.private = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(seed_hex))
        self.public = _pub_bytes(self.private.public_key())


def _sha1(*parts) -> bytes:
    return hashlib.sha1(b"".join(parts)).digest()


def srp_bytes(n: int) -> bytes:
    return n.to_bytes((n.bit_length() + 7) // 8, "big")


class WrongPin(Exception):
    """The iPhone was given another code than the one shown here."""


class PinSetup:
    """pair-setup-pin: the iPhone proves that its user reads the code on this PC, then sends its key.
    SRP-6a with SHA-1 and Apple's longer session key, see https://github.com/FDH2/UxPlay/wiki/crypto"""

    def __init__(self, identity: ServerIdentity, pin: str, user: str):
        self.identity, self.user = identity, user
        self.salt = b"\x01" + secrets.token_bytes(15)  # the hashes leave out leading zeros
        x = int.from_bytes(_sha1(self.salt, _sha1(f"{user}:{pin}".encode())), "big")
        self._v = pow(SRP_G, x, SRP_N)
        k = int.from_bytes(_sha1(SRP_N.to_bytes(256, "big"), SRP_G.to_bytes(256, "big")), "big")
        self.B = 0
        while self.B.bit_length() <= 2040:
            self._b = secrets.randbits(256)
            self.B = (k * self._v + pow(SRP_G, self._b, SRP_N)) % SRP_N
        self._key = None

    def hello(self) -> dict:
        return {"pk": srp_bytes(self.B), "salt": self.salt}

    # ponytail: an A or S that starts with a zero byte (1 in 128) may be hashed differently by the iPhone;
    # it then says that the code is wrong, and the next code works
    def check(self, a: bytes, proof: bytes) -> dict:
        A = int.from_bytes(a, "big")
        if self._key is not None or len(a) > 256 or A % SRP_N == 0:
            raise WrongPin
        u = int.from_bytes(_sha1(A.to_bytes(256, "big"), self.B.to_bytes(256, "big")), "big")
        s = srp_bytes(pow(A * pow(self._v, u, SRP_N), self._b, SRP_N))
        key = _sha1(s, bytes(4)) + _sha1(s, bytes(3), b"\x01")
        group = bytes(p ^ q for p, q in zip(_sha1(srp_bytes(SRP_N)), _sha1(srp_bytes(SRP_G))))
        m1 = _sha1(group, _sha1(self.user.encode()), self.salt, srp_bytes(A), srp_bytes(self.B), key)
        if not hmac.compare_digest(m1, proof):
            raise WrongPin
        self._key = key
        return {"proof": _sha1(srp_bytes(A), m1, key)}

    def finish(self, epk: bytes, tag: bytes):
        """Returns the iPhone's key, and the answer with ours."""
        if self._key is None:
            raise WrongPin
        aes = AESGCM(hashlib.sha512(b"Pair-Setup-AES-Key" + self._key).digest()[:16])
        iv = hashlib.sha512(b"Pair-Setup-AES-IV" + self._key).digest()[:16]
        nonce = lambda i: iv[:15] + bytes([(iv[15] + i) & 0xFF])  # noqa: E731
        self._key = None  # good for once
        try:
            theirs = aes.decrypt(nonce(1), epk + tag, None)
        except InvalidTag:
            raise WrongPin from None
        if len(theirs) != 32:
            raise WrongPin
        ours = aes.encrypt(nonce(2), self.identity.public, None)
        return theirs, {"epk": ours[:32], "authTag": ours[32:]}


class PairingSession:
    """Per-connection state of the pair-verify handshake."""

    def __init__(self, identity: ServerIdentity):
        self.identity = identity
        self.ecdh_secret = None
        self.verified = False
        self._our_ecdh_pub = None
        self._their_ecdh = None
        self._their_ed = None
        self._key = self._iv = None

    @property
    def client_key(self) -> str:
        """The iPhone's key, once it has proved that it is the owner; "" before."""
        return self._their_ed.hex() if self.verified else ""

    def pair_setup(self, data: bytes) -> bytes:
        if len(data) != 32:
            raise ValueError("invalid pair-setup data")
        return self.identity.public

    def pair_verify(self, data: bytes):
        """Returns response body (bytes) or b"" for the 2nd step; raises on error."""
        if len(data) < 4:
            raise ValueError("invalid pair-verify data")
        if data[0] == 1:
            if len(data) != 4 + 32 + 32:
                raise ValueError("invalid pair-verify step 1")
            self.verified = False
            self._their_ecdh = data[4:36]
            self._their_ed = data[36:68]
            ours = X25519PrivateKey.generate()
            self._our_ecdh_pub = _pub_bytes(ours.public_key())
            self.ecdh_secret = ours.exchange(X25519PublicKey.from_public_bytes(self._their_ecdh))
            self._key = hashlib.sha512(b"Pair-Verify-AES-Key" + self.ecdh_secret).digest()[:16]
            self._iv = hashlib.sha512(b"Pair-Verify-AES-IV" + self.ecdh_secret).digest()[:16]
            signature = self.identity.private.sign(self._our_ecdh_pub + self._their_ecdh)
            enc = Cipher(algorithms.AES(self._key), modes.CTR(self._iv)).encryptor()
            return self._our_ecdh_pub + enc.update(signature)
        if data[0] == 0:
            if len(data) != 4 + 64 or self._key is None:
                raise ValueError("invalid pair-verify step 2")
            ctr = Cipher(algorithms.AES(self._key), modes.CTR(self._iv)).decryptor()
            ctr.update(bytes(64))  # keystream already used for our own signature
            signature = ctr.update(data[4:68])
            try:
                Ed25519PublicKey.from_public_bytes(self._their_ed).verify(
                    signature, self._their_ecdh + self._our_ecdh_pub
                )
                self.verified = True
            except InvalidSignature:
                log.warning("pair-verify: client signature did not verify")
                raise
            return b""
        raise ValueError(f"unknown pair-verify flag {data[0]}")
