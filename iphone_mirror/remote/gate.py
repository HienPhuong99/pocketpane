"""Who may come in. No sockets and no Qt in here, so all of it can be tested."""
import base64
import hmac
import secrets
import struct
import time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

LINK_S, RESUME_S, MAX_S, PIN_TRIES = 600, 600, 12 * 3600, 5  # seconds; tries


class Channel:
    """AES-256-GCM, one key and one counter per direction: nothing can be read, changed, repeated or reordered."""
    def __init__(self, secret, nonces):
        k = HKDF(SHA256(), 64, nonces, b"pocketpane v1").derive(secret)
        self._in, self._out, self._n_in, self._n_out = AESGCM(k[:32]), AESGCM(k[32:]), 0, 0

    def seal(self, data):
        self._n_out += 1
        return self._out.encrypt(struct.pack(">4xQ", self._n_out), data, None)

    def open(self, data):  # raises InvalidTag: end the connection
        out = self._in.decrypt(struct.pack(">4xQ", self._n_in + 1), data, None)
        self._n_in += 1
        return out


class Gate:
    """One sharing session: one link, one device."""
    def __init__(self, pin=None, now=time.monotonic):
        self.now, self.start, self.pin = now, now(), pin
        self.link = secrets.token_bytes(16)   # goes into the address after '#'
        self.device = None                    # what the accepted device comes back with
        self.left_at, self.tries, self.closed = None, PIN_TRIES, False

    def link_text(self):
        return base64.urlsafe_b64encode(self.link).decode().rstrip("=") if self.link else ""

    def _secret(self, kind):
        t = self.now()
        if self.closed or t - self.start > MAX_S:
            return None
        if kind == "link":
            return self.link if self.link and t - self.start < (MAX_S if self.pin else LINK_S) else None
        if kind == "device" and self.device and (self.pin or self.left_at is None or t - self.left_at < RESUME_S):
            return self.device
        return None

    def hello(self, server_nonce, kind, client_nonce, mac):
        """-> (Channel, 4-digit code) or None. Unknown, expired, used and wrong all look the same."""
        secret = self._secret(kind)
        want = hmac.digest(secret or secrets.token_bytes(16), b"hello" + server_nonce + client_nonce, "sha256")
        if len(client_nonce) != 32 or not hmac.compare_digest(want, mac) or secret is None:
            return None
        code = int.from_bytes(hmac.digest(secret, b"code" + server_nonce + client_nonce, "sha256")[:4], "big") % 10000
        return Channel(secret, server_nonce + client_nonce), f"{code:04}"

    def check_pin(self, pin):
        if self.closed or self.pin is None:
            return False
        if hmac.compare_digest(str(pin).encode(), self.pin.encode()):
            return True
        self.tries -= 1
        if self.tries <= 0:
            self.closed = True
        return False

    def accept(self):
        """After the PC said yes (or the PIN was right). The link is dead from here on."""
        if self.closed or self.link is None:
            return None
        self.link, self.device = None, secrets.token_bytes(32)
        return self.device  # send it through the Channel only
