"""Send files to a phone on the same Wi-Fi.

A second, very small web server that exists only while something is being sent. It listens on one address of the home
network, knows nothing but the chosen files, and answers only to a random address that is shown as a QR code. The library
itself stays reachable from this computer alone."""
import asyncio, base64, hmac, html, ipaddress, mimetypes, os, re, secrets, socket, threading, time, zipfile
from pathlib import Path
import cv2, psutil
from fastapi import APIRouter, Body
from starlette.applications import Starlette
from starlette.responses import FileResponse, HTMLResponse, PlainTextResponse, StreamingResponse
from starlette.routing import Route
import db
from config import THUMBS

router = APIRouter()
PORT = int(os.environ.get("TRIPSORTER_PHONE_PORT", 8766))
IDLE, LIMIT = 45 * 60, 500
# adapters that a phone on the Wi-Fi cannot reach
UNREAL = re.compile(r"vpn|proton|wireguard|tailscale|zerotier|hamachi|vethernet|virtual|vmware|vbox|hyper-v|wsl|docker|loopback|bluetooth|^tun|^tap|^wg|^br-|^veth", re.I)
select = None       # set by server.py: the rows for a filter or a list of ids
_lock, _now = threading.RLock(), None


def addresses():
    """This computer's addresses in the home network, the likeliest first."""
    up = {n for n, s in psutil.net_if_stats().items() if s.isup}
    out = []
    for name, l in psutil.net_if_addrs().items():
        for a in l:
            if a.family != socket.AF_INET or name not in up:
                continue
            ip = ipaddress.ip_address(a.address)
            if ip.is_private and not ip.is_loopback and not ip.is_link_local:
                out.append({"ip": a.address, "name": name, "_": (bool(UNREAL.search(name)), not a.address.startswith("192.168."), a.address.startswith("172."), a.address.endswith(".1"))})
    return [{"ip": x["ip"], "name": x["name"]} for x in sorted(out, key=lambda x: x["_"])]


def _type(name):
    return {".heic": "image/heic", ".heif": "image/heif", ".mov": "video/quicktime", ".dng": "image/x-adobe-dng"}.get(Path(name).suffix.lower()) or mimetypes.guess_type(name)[0] or "application/octet-stream"


class Share:
    def __init__(self, files, ip):
        self.files, self.ip, self.key = files, ip, secrets.token_urlsafe(16)
        self.url = f"http://{ip}:{PORT}/{self.key}/"
        self.last, self.opened, self.sent, self.busy, self.server = time.time(), False, set(), 0, None
        used = set()
        for f in files:       # a ZIP and a download folder need different names
            stem, ext, n = Path(f["name"]).stem, Path(f["name"]).suffix, 1
            while f["name"].lower() in used:
                n += 1
                f["name"] = f"{stem} ({n}){ext}"
            used.add(f["name"].lower())

    # ---------- what the phone sees ----------
    def ok(self, req):
        self.last = time.time()
        return hmac.compare_digest(req.path_params["key"].encode(), self.key.encode())

    async def page(self, req):
        if not self.ok(req):
            return PlainTextResponse("Not found", 404)
        self.opened = True
        return HTMLResponse(page(self.files), headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"})

    def _file(self, req):
        n = req.path_params["n"]
        return self.files[n] if self.ok(req) and n < len(self.files) else None

    async def thumb(self, req):
        f = self._file(req)
        return FileResponse(f["thumb"], headers={"Cache-Control": "private, max-age=600"}) if f and f["thumb"] and f["thumb"].exists() else PlainTextResponse("", 404)

    async def get(self, req):
        f = self._file(req)
        if not f:
            return PlainTextResponse("Not found", 404)
        if not os.path.isfile(f["path"]):
            return PlainTextResponse("This file is not on the computer any more.", 404)
        share, n = self, req.path_params["n"]

        class Counted(FileResponse):
            async def __call__(self, scope, receive, send):
                share.busy += 1
                if scope["method"] == "GET" and not show:
                    share.sent.add(n)
                try:
                    await super().__call__(scope, receive, send)
                finally:
                    share.busy -= 1
                    share.last = time.time()
        show = "view" in req.query_params
        return Counted(f["path"], media_type=_type(f["name"]), filename=f["name"], content_disposition_type="inline" if show else "attachment")

    async def zip(self, req):
        if not self.ok(req):
            return PlainTextResponse("Not found", 404)

        async def body():
            self.busy += 1
            self.sent |= set(range(len(self.files)))
            try:
                it = zipped(self.files)
                while (b := await asyncio.to_thread(next, it, None)) is not None:
                    self.last = time.time()
                    yield b
            finally:
                self.busy -= 1
        return StreamingResponse(body(), media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="TripSorter.zip"'})

    # ---------- running ----------
    def start(self):
        import uvicorn
        sock = socket.socket()
        if os.name == "nt":       # nobody else may listen on the same address
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((self.ip, PORT))
            sock.listen(64)
        except OSError as e:
            sock.close()
            raise RuntimeError(f"The connection for the phone could not be opened ({e.strerror or e}). Try again in a moment.") from e
        app = Starlette(routes=[Route("/{key}/", self.page), Route("/{key}/t/{n:int}", self.thumb), Route("/{key}/f/{n:int}", self.get), Route("/{key}/all.zip", self.zip)])
        self.server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False, server_header=False, timeout_graceful_shutdown=2, lifespan="off"))
        threading.Thread(target=self.server.run, kwargs={"sockets": [sock]}, daemon=True).start()
        end = time.time() + 5
        while not self.server.started and time.time() < end:
            time.sleep(0.05)

    def _watch(self):
        while _now is self:
            if not self.busy and time.time() - self.last > IDLE:
                return stop(self)
            time.sleep(5)

    def stop(self):
        if self.server:
            self.server.should_exit = True
            end = time.time() + 5
            while self.server.started and time.time() < end and any(getattr(s, "is_serving", lambda: False)() for s in getattr(self.server, "servers", [])):
                time.sleep(0.05)


class _Pipe:
    """Lets zipfile write into a download instead of a file."""
    def __init__(self):
        self.b, self.n = [], 0

    def write(self, d):
        self.b.append(bytes(d))
        self.n += len(d)
        return len(d)

    def tell(self):
        return self.n

    def flush(self):
        pass

    def seekable(self):
        return False

    def take(self):
        b, self.b = b"".join(self.b), []
        return b


def zipped(files):
    """The files as one ZIP, made while it is sent. Not compressed: photos and videos already are."""
    out = _Pipe()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED, allowZip64=True) as z:
        for f in files:
            try:
                src = open(f["path"], "rb")
            except OSError:
                continue       # gone meanwhile: the rest still arrives
            with src:
                i = zipfile.ZipInfo(f["name"], time.localtime(max(os.path.getmtime(f["path"]), 315619200))[:6])
                i.file_size = os.path.getsize(f["path"])
                with z.open(i, "w", force_zip64=True) as dst:
                    while b := src.read(1 << 20):
                        dst.write(b)
                        yield out.take()
            yield out.take()
    yield out.take()


def _size(b):
    return f"{b / 1e9:.1f} GB" if b >= 1e9 else f"{b / 1e6:.1f} MB" if b >= 1e6 else f"{b / 1e3:.0f} KB"


def page(files):
    e = html.escape
    n, total = len(files), sum(f["size"] for f in files)
    cards = "".join(f"""<li><a class=p href="f/{i}?view" target=_blank rel=noopener>{f'<img src="t/{i}" loading=lazy alt="">' if f['thumb'] else ''}{'<i>▶</i>' if f['kind'] == 'video' else ''}</a>
<div><b>{e(f['name'])}</b><small>{_size(f['size'])}</small></div><a class=s href="f/{i}" download="{e(f['name'])}">Save</a></li>""" for i, f in enumerate(files))
    many = f"""<button id=all>Save all {n}</button><a class=z href="all.zip" download>or as one ZIP file</a>""" if n > 1 else ""
    return f"""<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><meta name=robots content=noindex><title>From TripSorter</title>
<style>:root{{color-scheme:dark}}*{{box-sizing:border-box}}body{{margin:0;background:#141517;color:#eceae4;font:16px/1.45 system-ui,sans-serif;padding:18px 16px 60px;max-width:900px;margin:auto}}
h1{{font-size:21px;margin:0 0 2px}}p{{color:#a3a29b;margin:0 0 16px}}#all{{font:600 17px system-ui;width:100%;padding:15px;border:0;border-radius:12px;background:#f0b13c;color:#1d1604}}#all:disabled{{opacity:.6}}
.z{{display:block;text-align:center;color:#a3a29b;padding:13px;margin-bottom:6px}}ul{{list-style:none;padding:0;margin:0;display:grid;gap:9px;grid-template-columns:repeat(auto-fill,minmax(300px,1fr))}}
li{{display:flex;align-items:center;gap:12px;background:#222428;border-radius:12px;padding:9px}}.p{{position:relative;width:72px;height:72px;flex:none;border-radius:8px;background:#0f1011;overflow:hidden;display:grid;place-items:center;color:#fff;text-decoration:none}}
.p img{{width:100%;height:100%;object-fit:cover}}.p i{{position:absolute;font-style:normal;text-shadow:0 0 6px #000}}li div{{flex:1;min-width:0}}li b{{display:block;font-weight:500;font-size:14px;overflow-wrap:anywhere;max-height:3em;overflow:hidden}}small{{color:#a3a29b}}
.s{{background:#33363b;color:inherit;text-decoration:none;border-radius:9px;padding:11px 16px;font-weight:600}}.s.d{{background:none;color:#7fce9b}}</style>
<h1>{n} {'file' if n == 1 else 'files'} from TripSorter</h1><p>{_size(total)}. They go to your Downloads and show up in the gallery. If the browser asks, allow several downloads and choose Keep.</p>{many}<ul>{cards}</ul>
<script>const L=[...document.querySelectorAll('.s')];L.forEach(a=>a.addEventListener('click',()=>setTimeout(()=>{{a.textContent='Saved';a.classList.add('d')}},400)));
const b=document.getElementById('all');if(b)b.onclick=async()=>{{b.disabled=true;let i=0;for(const a of L){{b.textContent='Saving '+(++i)+' of '+L.length;a.click();await new Promise(r=>setTimeout(r,900))}}b.textContent='All downloads started';setTimeout(()=>{{b.disabled=false;b.textContent='Save all again'}},8000)}}</script></html>"""


# ---------- for the page on this computer ----------
def stop(only=None):
    global _now
    with _lock:
        s = _now
        if s and (only is None or s is only):
            _now = None
            s.stop()


def public():
    s = _now
    if not s:
        return {"on": False}
    im = cv2.QRCodeEncoder.create().encode(s.url)
    im = cv2.copyMakeBorder(cv2.resize(im, None, fx=6, fy=6, interpolation=cv2.INTER_NEAREST), 24, 24, 24, 24, cv2.BORDER_CONSTANT, value=255)
    return {"on": True, "url": s.url, "qr": "data:image/png;base64," + base64.b64encode(cv2.imencode(".png", im)[1]).decode(), "ip": s.ip, "addresses": addresses(),
            "n": len(s.files), "size": sum(f["size"] for f in s.files), "opened": s.opened, "sent": len(s.sent), "busy": s.busy > 0}


@router.get("/api/phone")
def status():
    return public()


@router.post("/api/phone/start")
def start(b: dict = Body()):
    global _now
    if b.get("ip") and _now and not b.get("ids") and not b.get("filter") and not b.get("highlight"):
        files = _now.files        # the same files on another address
    elif b.get("highlight"):
        h = db.one("SELECT name,file FROM highlights WHERE id=?", (int(b["highlight"]),))
        if not h or not h["file"] or not os.path.isfile(h["file"]):
            raise ValueError("The finished video is not in the Highlights folder any more. Make it again first")
        files = [{"name": os.path.basename(h["file"]), "path": h["file"], "size": os.path.getsize(h["file"]), "kind": "video", "thumb": None}]
    else:
        rows = select(b)
        if len(rows) > LIMIT:
            raise ValueError(f"{len(rows):,} files are too many at once. Select up to {LIMIT}, or use Export")
        files = [{"name": m["name"], "path": m["path"], "size": m["size"], "kind": m["kind"], "thumb": THUMBS / f"{m['id']}.jpg"}
                 for m in sorted(rows, key=lambda m: (m["taken"] or 0, m["id"])) if os.path.isfile(m["path"])]
    if not files:
        raise ValueError("None of these files can be found. Press Refresh in the library")
    have = [a["ip"] for a in addresses()]
    if not have:
        raise RuntimeError("This PC is not connected to a home network. Connect it to the same router as your phone")
    ip = b.get("ip") if b.get("ip") in have else have[0]
    with _lock:
        stop()
        s = Share([dict(f) for f in files], ip)
        s.start()
        _now = s
        threading.Thread(target=s._watch, daemon=True).start()
    return public()


@router.post("/api/phone/stop")
def stop_now(b: dict = Body()):
    stop()
    return {}
