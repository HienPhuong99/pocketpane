"""An address on the Internet for one local port, without an account or router settings: a Cloudflare quick
tunnel. cloudflared is downloaded once, in a fixed version, into the app's own folder."""
import hashlib
import json
import logging
import os
import queue
import re
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

from ..control import usb

log = logging.getLogger(__name__)

VERSION = "2026.12.2"
SHA256 = "6957105acaf646bd45a85f651057bde93738a7124dc41d6324f8abfe530a7264"
SIZE_MB = 56
LINK = f"https://github.com/cloudflare/cloudflared/releases/download/{VERSION}/cloudflared-windows-amd64.exe"
# api.trycloudflare.com appears in error lines: it is the service, not the tunnel
URL = re.compile(r"https://(?!api\.)([a-z0-9-]+\.trycloudflare\.com)(?![\w.-])")


class TunnelError(Exception):
    pass


def _path(folder):
    return Path(folder) / f"cloudflared-{SHA256[:12]}.exe"


def _is_genuine(exe):
    try:
        with exe.open("rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest() == SHA256
    except OSError:
        return False


def installed(folder):
    return _path(folder).exists()


def program(folder, link=LINK, cancelled=lambda: False):
    """The path of cloudflared.exe, downloaded if need be and checked before every start, as other programs
    of the user can write to the folder."""
    exe = _path(folder)
    if _is_genuine(exe):
        return exe
    exe.parent.mkdir(parents=True, exist_ok=True)
    part = exe.with_suffix(f".{os.getpid()}.part")
    try:
        with urllib.request.urlopen(link, timeout=30) as r, part.open("wb") as f:
            while data := r.read(1 << 20):
                if cancelled():
                    raise TunnelError("cancelled")
                f.write(data)
                if f.tell() > 200 << 20:
                    raise TunnelError("the downloaded file is too big")
        if not _is_genuine(part):
            raise TunnelError("the downloaded cloudflared is not the expected file")
        os.replace(part, exe)
    except OSError as e:
        raise TunnelError(f"could not download cloudflared: {e}") from e
    finally:
        part.unlink(missing_ok=True)
    return exe


class Tunnel:
    """Runs until stop(), or until this process ends in whatever way. on_lost() when it ends by itself."""

    def __init__(self, exe, port, config, on_lost=lambda: None):
        """config: path for a file with only {} in it. Without one, the user's own ~/.cloudflared/config.yml
        would win over --url and something else would be published."""
        config = Path(config)
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text("{}\n")
        # variables named TUNNEL_* set options too
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("TUNNEL_")}
        # http2: measured from Vietnam, 60-80 ms one way; quic took 700-4000 ms
        command = [*(exe if isinstance(exe, list) else [str(exe)]), "tunnel", "--config", str(config),
                   "--no-autoupdate", "--metrics", "127.0.0.1:0", "--protocol", "http2",
                   "--url", f"http://127.0.0.1:{port}"]
        self.on_lost, self._stopping, self._said = on_lost, False, queue.SimpleQueue()
        self.host = None
        try:
            self._proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                          stderr=subprocess.PIPE, creationflags=usb.NO_WINDOW, env=env, text=True,
                                          encoding="utf-8", errors="replace")
        except OSError as e:
            raise TunnelError(f"could not start cloudflared: {e}") from e
        if not usb._tie_to_job(self._proc):  # it must never outlive the app: the port could become another program's
            self.stop()
            raise TunnelError("could not tie cloudflared to PocketPane")
        threading.Thread(target=self._read, name="tunnel", daemon=True).start()

    def _read(self):  # to the end: a full pipe would block cloudflared
        ready, last = False, ""
        for line in self._proc.stderr:
            if not self.host and (m := URL.search(line)):
                self.host = m[1]
            if " ERR " in line or "failed" in line:
                last = line.strip()[:300]
            if not ready and self.host and "Registered tunnel connection" in line:
                ready = True
                self._said.put(None)
        self._proc.wait()
        self._said.put(last or f"cloudflared ended ({self._proc.returncode})")
        if ready and not self._stopping:
            log.info("the tunnel ended: %s", last or self._proc.returncode)
            self.on_lost()

    def wait(self, timeout=40):
        """-> its host name, once browsers can find it."""
        try:
            error = self._said.get(timeout=timeout)
        except queue.Empty:
            error = "no answer from Cloudflare"
        if error:
            self.stop()
            raise TunnelError(error)
        # Whoever asks for the name too early is told for a minute that there is none, and so is everybody
        # behind the same router. So ask Cloudflare's resolver itself.
        until = time.monotonic() + 45
        while not self._stopping and time.monotonic() < until and not known(self.host):
            time.sleep(1)
        if self._stopping:
            raise TunnelError("cancelled")
        return self.host

    def stop(self):
        self._stopping = True
        self._proc.kill()  # nothing to save; the address dies with the connection
        self._proc.wait(5)


def known(host):
    request = urllib.request.Request(f"https://1.1.1.1/dns-query?name={host}&type=A",
                                     headers={"Accept": "application/dns-json"})
    try:
        with urllib.request.urlopen(request, timeout=5) as r:
            return bool(json.loads(r.read(65536)).get("Answer"))
    except (OSError, ValueError):
        return False
