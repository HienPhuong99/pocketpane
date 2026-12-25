"""Send files between this PC and a phone on the same network, through a page the phone opens by QR code.
No app is needed on the phone. The page works for whoever has its address, until stop().
"""
import contextlib
import html
import http.server
import json
import logging
import mimetypes
import os
import re
import secrets
import shutil
import threading
import unicodedata
import urllib.parse
from pathlib import Path

log = logging.getLogger(__name__)

PAGE = """<!doctype html><html lang="vi"><meta charset="utf-8"><title>PocketPane</title>
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light dark">
<style>body{font:17px -apple-system,system-ui,sans-serif;max-width:32rem;margin:0 auto;padding:24px 20px}
h1{font-size:28px;margin:0 0 20px}h2{font-size:17px;margin:28px 0 8px}
.row{display:flex;justify-content:space-between;gap:12px;padding:14px 16px;margin:8px 0;border-radius:14px;
background:#8882;text-decoration:none;color:inherit;overflow-wrap:anywhere}.row span{opacity:.6;white-space:nowrap}
label{display:block;text-align:center;padding:16px;border-radius:14px;background:#0a60d0;color:#fff;font-weight:600}
label:focus-within{outline:3px solid #6af}input{position:absolute;opacity:0;width:1px}</style>
<h1>PocketPane</h1><h2>Từ máy tính</h2>__FILES__
<h2>Gửi sang máy tính</h2><label>Chọn ảnh hoặc tệp<input type="file" multiple></label><div id="sent" aria-live="polite"></div>
<script>document.querySelector("input").onchange=async e=>{for(const f of [...e.target.files]){
const r=document.createElement("div");r.className="row";const n=document.createElement("b");n.textContent=f.name;
const s=document.createElement("span");s.textContent="0%";r.append(n,s);sent.append(r);
await new Promise(d=>{const x=new XMLHttpRequest();x.open("POST","up?name="+encodeURIComponent(f.name));
x.upload.onprogress=p=>{if(p.total)s.textContent=Math.round(p.loaded/p.total*100)+"%"};
x.onload=()=>{s.textContent=x.status==200?"Đã gửi":"Lỗi: "+x.responseText;d()};x.onerror=()=>{s.textContent="Mất kết nối";d()};
x.send(f)})}e.target.value=""}</script></html>"""


def clean_name(name):
    """A file name from the network, safe to create on Windows (no folders, no reserved names)."""
    name = re.sub(r'[\x00-\x1f<>:"/\\|?*]', "_", unicodedata.normalize("NFC", str(name))).strip(" .")[-150:].strip(" .")
    if not name or re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", name):
        name = "_" + name
    return name


def size_text(n):
    for unit in ("B", "KB", "MB"):
        if n < 1000:
            return f"{n:.0f} {unit}"
        n /= 1000
    return f"{n:.1f} GB"


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def process_request(self, request, address):
        if threading.active_count() > 100:  # one thread for each connection
            self.shutdown_request(request)
        else:
            super().process_request(request, address)


class FileShare:
    def __init__(self, folder, on_received=lambda path: None):
        self.folder, self.on_received = Path(folder), on_received
        self.files = []
        self.url = None
        self._server = None

    def start(self, address):
        """Returns the address of the page. ponytail: plain HTTP, so someone who can read the traffic of
        this network can read the files too; HTTPS without a warning needs a certificate of our own."""
        if self._server is None:
            base = "/" + secrets.token_urlsafe(16) + "/"
            handler = type("Handler", (_Handler,), {"share": self, "base": base})
            self._server = _Server((address, 0), handler)
            threading.Thread(target=self._server.serve_forever, name="file-share", daemon=True).start()
            self.url = f"http://{address}:{self._server.server_port}{base}"
        return self.url

    def offer(self, paths):
        self.files += [p for p in map(Path, paths) if p.is_file() and p not in self.files]

    def stop(self):
        server, self._server, self.url, self.files = self._server, None, None, []
        if server is not None:
            server.shutdown()
            server.server_close()


class _Handler(http.server.BaseHTTPRequestHandler):
    share = base = None
    timeout = 60  # seconds without any data

    def log_message(self, *args):
        pass  # the address in it is the key to the page

    def _path(self):
        path, _, query = self.path.partition("?")
        # a connection from before stop() may still be open
        if self.share._server is not self.server or not secrets.compare_digest(path[:len(self.base)].encode(), self.base.encode()):
            self.send_error(404)
            return None, None
        return path[len(self.base):], urllib.parse.parse_qs(query)

    def _reply(self, body, kind="text/html; charset=utf-8", status=200):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path, _ = self._path()
        if path is None:
            return
        files = self.share.files
        if path == "":
            rows = "".join(f'<a class="row" href="f/{i}" download><b>{html.escape(p.name)}</b>'
                           f"<span>{size_text(p.stat().st_size)}</span></a>" for i, p in enumerate(files) if p.is_file())
            self._reply(PAGE.replace("__FILES__", rows or "<p>Chưa có tệp nào. Kéo tệp vào cửa sổ PocketPane.</p>").encode())
            return
        number = path.removeprefix("f/")
        if not number.isascii() or not number.isdigit() or int(number) >= len(files) or not files[int(number)].is_file():
            self.send_error(404)
            return
        file = files[int(number)]
        with file.open("rb") as f:
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(file.name)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(file.stat().st_size))
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(file.name, safe=""))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            while self.share._server is self.server and (data := f.read(1 << 20)):
                self.wfile.write(data)

    def do_POST(self):
        path, query = self._path()
        if path is None:
            return
        length = self.headers.get("Content-Length", "")
        if path != "up" or not length.isdigit():
            self.send_error(400)
            return
        left, folder = int(length), self.share.folder
        folder.mkdir(parents=True, exist_ok=True)
        if left > shutil.disk_usage(folder).free - (500 << 20):
            self.close_connection = True
            self._reply("không đủ chỗ trên máy tính".encode(), "text/plain; charset=utf-8", 507)
            return
        name = Path(clean_name(query.get("name", ["file"])[0]))
        part = folder / f".{secrets.token_hex(8)}.part"
        try:
            with part.open("xb") as f:
                while left:
                    data = self.rfile.read(min(left, 1 << 20))
                    if not data or self.share._server is not self.server:
                        raise ConnectionError("the phone stopped sending, or the page was closed")
                    f.write(data)
                    left -= len(data)
            n = 1
            while True:
                target = folder / (name if n == 1 else f"{name.stem} ({n}){name.suffix}")
                try:
                    part.rename(target)  # on Windows this never replaces a file
                    break
                except FileExistsError:
                    n += 1
            if os.name == "nt":  # like a browser: Windows asks before it opens a program from elsewhere
                with contextlib.suppress(OSError), open(f"{target}:Zone.Identifier", "w") as f:
                    f.write("[ZoneTransfer]\nZoneId=3\n")
        finally:
            part.unlink(missing_ok=True)
        log.info("received a file (%d bytes)", int(length))
        self._reply(json.dumps({"ok": True}).encode(), "application/json")
        self.share.on_received(target)
