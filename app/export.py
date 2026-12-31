"""Export: copy, link or compress a selection into folders. Originals are only ever read."""
import hashlib, io, json, os, queue, re, shutil, subprocess, threading
from collections import deque
from PIL import JpegImagePlugin, Image
import db
from config import FFMPEG, MARKER, NO_WINDOW, workers
from jobs import run_parallel
from media import gpu_decode_available, open_photo, probe

# constant-quality levels per encoder: (near-lossless, balanced, small)
huge = threading.Semaphore(6)     # 100-200 MP photos need gigabytes each while open
LEVELS = {"high": 0, "balanced": 1, "small": 2}
ENC = {
    "hevc": {"gpu": ("hevc_nvenc", (21, 26, 31)), "cpu": ("libx265", (18, 22, 26))},
    "av1": {"gpu": ("av1_nvenc", (25, 32, 38)), "cpu": ("libsvtav1", (22, 29, 36))},
    "h264": {"gpu": ("h264_nvenc", (19, 23, 28)), "cpu": ("libx264", (17, 20, 24))},
}
TONEMAP = ("zscale=t=linear:npl=203,format=gbrpf32le,zscale=p=bt709,tonemap=mobius:param=0.45:desat=0,"
           "zscale=t=bt709:m=bt709:r=tv,format=yuv420p,eq=saturation=1.09:contrast=1.03")


def encoder_args(codec, lane, quality, ten):
    name, q = ENC[codec][lane]
    q = str(q[LEVELS[quality]])
    if name.endswith("nvenc"):
        a = ["-c:v", name, "-preset", "p6", "-tune", "hq", "-rc", "vbr", "-cq", q, "-b:v", "0", "-multipass", "qres",
             "-rc-lookahead", "32", "-spatial-aq", "1", "-temporal-aq", "1"]
        if codec == "hevc":
            a += ["-profile:v", "main10" if ten else "main"]
        return a + ["-pix_fmt", "p010le" if ten else "yuv420p"]
    a = ["-c:v", name, "-crf", q, "-preset", {"libx265": "medium", "libsvtav1": "6", "libx264": "slow"}[name]]
    if name == "libx265":
        a += ["-x265-params", "log-level=error"]
    return a + ["-pix_fmt", "yuv420p10le" if ten else "yuv420p"]


_enc = {}


def gpu_encoder(codec):
    """Really encode a few frames rather than trusting the driver's word."""
    if codec not in _enc:
        r = subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=30:d=1,settb=1/90000",
                            "-fps_mode", "passthrough", "-enc_time_base", "demux",
                            *encoder_args(codec, "gpu", "balanced", False), "-f", "null", "-"],
                           capture_output=True, creationflags=NO_WINDOW)
        _enc[codec] = r.returncode == 0
    return _enc[codec]


def fit(info, short):
    w, h = info["w"], info["h"]
    r = min(1, short / min(w, h)) if short else 1
    return [max(2, round(x * r / 2) * 2) for x in (w, h)], r < 1


def encode_video(src, out, info, o, lane, job, key, name):
    (w, h), scaled = fit(info, int(o.get("height") or 0))
    codec = o["codec"]
    ten = codec != "h264" and (info["hdr"] or info["ten_bit"])
    vf = [f"scale={w}:{h}:flags=lanczos"] if scaled or info["w"] % 2 or info["h"] % 2 else []
    if codec == "h264" and info["hdr"]:
        vf.append(TONEMAP)
    attempts = [(lane, True, "copy"), (lane, False, "aac")] if lane == "gpu" else [("cpu", False, "copy"), ("cpu", False, "aac")]
    if lane == "gpu":
        attempts.append(("cpu", False, "aac"))
    msg = ""
    for ln, hw, audio in attempts:
        cmd = [FFMPEG, "-nostdin", "-y", "-v", "error", "-progress", "pipe:1", "-nostats"]
        if hw and gpu_decode_available():
            cmd += ["-hwaccel", "cuda"]
        cmd += ["-i", src, "-map", "0:v:0", "-map", "0:a?", "-map_metadata", "0"]
        if vf:
            cmd += ["-vf", ",".join(vf)]
        # passthrough keeps every frame at its original time, including variable-frame-rate phone video
        cmd += ["-fps_mode", "passthrough", "-enc_time_base", "demux", *encoder_args(codec, ln, o["quality"], ten)]
        cmd += ["-c:a", "copy"] if audio == "copy" else ["-c:a", "aac", "-b:a", "192k"]
        if codec == "hevc":
            cmd += ["-tag:v", "hvc1"]
        cmd += ["-movflags", "+faststart", "-f", "mp4", out]
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf8",
                             errors="replace", creationflags=NO_WINDOW)
        err = deque(maxlen=8)
        t = threading.Thread(target=lambda: err.extend(p.stderr), daemon=True)
        t.start()
        for line in p.stdout:
            if job.cancelled():
                p.kill()
            m = re.match(r"out_time_us=(\d+)", line)
            if m and info["duration"]:
                job.note(key, name, min(1, int(m[1]) / 1e6 / info["duration"]))
        p.wait(); t.join(2)
        if job.cancelled():
            return None
        if p.returncode == 0:
            try:
                v = probe(out)
                if info["duration"] and abs(v["duration"] - info["duration"]) > max(1, info["duration"] * 0.02):
                    msg = f"length changed from {info['duration']:.1f}s to {v['duration']:.1f}s"
                elif info["audio"] and not v["audio"]:
                    msg = "sound went missing"
                else:
                    return ENC[codec][ln][0]
            except ValueError as e:
                msg = str(e)
        else:
            msg = " ".join(err)
    raise RuntimeError("Encoding failed: " + msg[-250:])


def compress_photo(src, out, limit, fmt):
    """Highest quality that fits. Never below quality 90: past that, shrink the picture instead."""
    with open_photo(src) as im:
        exif, icc = im.info.get("exif"), im.info.get("icc_profile")
        if im.format in ("JPEG", "MPO"):
            sub = 2 if JpegImagePlugin.get_sampling(im) == 2 else 0
        else:
            sub = 2 if im.format in ("HEIF", "AVIF") else 0
        if exif is None and im.getexif():
            exif = im.getexif().tobytes()
        im.load()
        if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
            rgba = im.convert("RGBA")
            im = Image.new("RGB", im.size, "white")
            im.paste(rgba, mask=rgba.split()[3])
        elif im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        meta = {k: v for k, v in (("exif", exif), ("icc_profile", icc)) if v}

        def enc(img, q):
            b = io.BytesIO()
            kw = {"subsampling": sub, "optimize": True} if fmt == "JPEG" else {"method": 4}
            try:
                img.save(b, fmt, quality=q, **kw, **meta)
            except (ValueError, OSError):
                b = io.BytesIO()     # oversized embedded thumbnail or maker notes
                img.save(b, fmt, quality=q, **kw, **({"icc_profile": icc} if icc else {}))
            return b.getvalue()

        full, scale = im, 1.0
        if fmt == "WEBP" and max(im.size) > 16383:
            scale = 16383 / max(im.size)
        for _ in range(8):
            img = full if scale == 1 else full.resize([max(1, round(x * scale)) for x in full.size], Image.LANCZOS)
            data, q = enc(img, 90), 90
            if len(data) <= limit:
                lo, hi = 91, 97
                while lo <= hi:
                    mid = (lo + hi) // 2
                    d = enc(img, mid)
                    if len(d) <= limit:
                        data, q, lo = d, mid, mid + 1
                    else:
                        hi = mid - 1
                break
            scale *= min(0.97, (limit / len(data)) ** 0.5 * 0.99)
        else:
            raise RuntimeError("Could not reach the size limit")
        with open(out, "wb") as f:
            f.write(data)
        return f"quality {q}" + ("" if scale == 1 else f", {img.width}x{img.height}")


def safe(name):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "_"
    return "_" + name if re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)", name) else name


class Exporter:
    def __init__(self, job, items, dest, o):
        self.job, self.items, self.dest, self.o = job, items, os.path.abspath(dest), o
        self.names, self.l = set(), threading.Lock()
        sig = {k: o.get(k) for k in ("layout", "link", "videos", "photos")}
        self.key = hashlib.sha1(json.dumps([sig, self.dest], sort_keys=True).encode()).hexdigest()[:16]
        self.before = self.after = 0
        self.who = {}
        if o["layout"] == "person":
            for r in db.q("SELECT mp.media_id, p.name FROM media_people mp JOIN people p ON p.id=mp.person_id"):
                self.who.setdefault(r["media_id"], []).append(safe(r["name"]))

    def folders(self, m):
        lay = self.o["layout"]
        if m["status"] != "done" and lay in ("albums", "person"):
            return ["Not scanned"]
        if lay == "albums":
            return ["People" if m["album"] == "people" else "Environment"]
        if lay == "person":
            return self.who.get(m["id"]) or ["Environment"]
        if lay == "source":
            return [os.path.relpath(os.path.dirname(m["path"]), m["root"])]
        return ["."]

    def claim(self, folder, name):
        d = os.path.normpath(os.path.join(self.dest, folder))
        os.makedirs(d, exist_ok=True)
        stem, ext = os.path.splitext(name)
        with self.l:
            n, p = 1, os.path.join(d, name)
            while os.path.normcase(p) in self.names or os.path.exists(p):
                n += 1
                p = os.path.join(d, f"{stem} ({n}){ext}")
            self.names.add(os.path.normcase(p))
        return p

    def put(self, src, dst, link):
        if link:
            try:
                return os.link(src, dst)
            except OSError:
                pass
        part = dst + ".part"
        shutil.copy2(src, part)
        os.replace(part, dst)

    def one(self, m, lane="cpu"):
        job, o = self.job, self.o
        if job.cancelled():
            return
        old = db.one("SELECT * FROM outputs WHERE media_id=? AND key=?", (m["id"], self.key))
        if old and os.path.exists(old["path"]) and os.path.getsize(old["path"]) == old["after"]:
            job.skipped += 1
            return job.step(self.cost(m))
        job.note(m["id"], m["name"])
        ok, tmp = True, None
        try:
            if shutil.disk_usage(self.dest).free < 2e9:
                job.cancel()
                raise RuntimeError("Less than 2 GB free on the destination drive, so the export stopped")
            v, ph = o["videos"], o["photos"]
            stem, ext = os.path.splitext(m["name"])
            note, folders = "original", self.folders(m)
            limit = int(float(ph.get("max_mb") or 8) * 1e6) - 50_000
            if m["kind"] == "video" and v["mode"] == "encode":
                info = probe(m["path"])
                first = self.claim(folders[0], stem + ".mp4")
                tmp = first + ".part"
                note = encode_video(m["path"], tmp, info, v, lane, job, m["id"], m["name"])
                if job.cancelled():
                    return
                if os.path.getsize(tmp) >= m["size"] * 0.97:
                    os.remove(tmp)
                    first = self.claim(folders[0], m["name"]) if ext.lower() != ".mp4" else first
                    self.put(m["path"], first, o.get("link"))
                    note = "original kept (already smaller)"
                else:
                    shutil.copystat(m["path"], tmp)
                    os.replace(tmp, first)
            elif m["kind"] == "photo" and ph["mode"] == "fit" and (m["size"] > limit):
                fmt = "WEBP" if ph.get("format") == "webp" else "JPEG"
                first = self.claim(folders[0], stem + (".webp" if fmt == "WEBP" else ".jpg"))
                tmp = first + ".part"
                if (m["w"] or 0) * (m["h"] or 0) > 60e6:
                    with huge:
                        note = compress_photo(m["path"], tmp, limit, fmt)
                else:
                    note = compress_photo(m["path"], tmp, limit, fmt)
                shutil.copystat(m["path"], tmp)
                os.replace(tmp, first)
            else:
                first = self.claim(folders[0], m["name"])
                self.put(m["path"], first, o.get("link"))
            for f in folders[1:]:
                self.put(first, self.claim(f, os.path.basename(first)), True)
            size = os.path.getsize(first)
            with self.l:
                self.before += m["size"]; self.after += size
                job.result.update(before=self.before, after=self.after)
            db.run("INSERT OR REPLACE INTO outputs VALUES(?,?,?,?,?,?)", (m["id"], self.key, first, m["size"], size, note))
        except Exception as e:
            ok = False
            job.problem(m["name"], e)
        finally:
            if tmp and os.path.exists(tmp):
                os.remove(tmp)
            job.note(m["id"])
        if not job.cancelled():
            job.step(self.cost(m), ok)

    def cost(self, m):
        if m["kind"] == "video" and self.o["videos"]["mode"] == "encode":
            return max(1, m["duration"] or 1) * (m["fps"] or 30) / 30 * max(1, (m["w"] or 1920) * (m["h"] or 1080) / 2e6) ** 0.5
        return 0.5 if self.o["photos"]["mode"] == "fit" else m["size"] / 2e8

    def run(self):
        os.makedirs(self.dest, exist_ok=True)
        open(os.path.join(self.dest, MARKER), "a").close()
        self.job.result["dest"] = self.dest
        w = workers()
        enc = self.o["videos"]["mode"] == "encode"
        vids = [m for m in self.items if m["kind"] == "video" and enc]
        rest = [m for m in self.items if not (m["kind"] == "video" and enc)]
        groups = [(w["images"] if self.o["photos"]["mode"] == "fit" else 4, rest, self.one)]
        if vids:
            self.job.phase = "Testing the GPU encoder"
            gpu = gpu_encoder(self.o["videos"]["codec"])
            lanes = ["gpu"] * (w["nvenc"] if gpu else 0) + ["cpu"] * (w["cpu_encode"] if not gpu or self.o["videos"].get("cpu_too") else 0)
            self.job.result["encoder"] = f"{lanes.count('gpu')} GPU + {lanes.count('cpu')} CPU encodes at once"
            todo = queue.Queue()
            for m in sorted(vids, key=self.cost, reverse=True):
                todo.put(m)

            def lane_loop(lane):
                while not self.job.cancelled():
                    try:
                        self.one(todo.get_nowait(), lane)
                    except queue.Empty:
                        return
            groups.append((len(lanes), lanes, lane_loop))
        self.job.begin("Exporting", len(self.items), sum(map(self.cost, self.items)))
        run_parallel(groups)
        self.job.phase = "Finished"
