"""Renders a highlight video: every shot is prepared in the background, blended, titled and encoded."""
import json, os, queue, subprocess, threading, wave
from datetime import datetime
from pathlib import Path
import cv2, numpy as np
from PIL import Image, ImageDraw, ImageFont, features
import db
from config import DATA, FFMPEG, MARKER, NO_WINDOW, ROOT
from export import TONEMAP, encoder_args, gpu_encoder, safe
from media import gpu_decode_available, load_photo, probe

SHAPES = {"tall": (9, 16), "wide": (16, 9), "square": (1, 1)}
SR = 48000
OUT, DRAFTS = ROOT / "Highlights", DATA / "drafts"


def canvas(o, draft):
    a, b = SHAPES.get(o.get("shape"), (9, 16))
    short = 480 if draft else 2160 if o.get("quality") == "4k" else 1080
    w, h = (short * a / b, short) if a > b else (short, short * b / a)
    return int(round(w / 2) * 2), int(round(h / 2) * 2)


TURN = {90: "transpose=1,", 270: "transpose=2,", 180: "hflip,vflip,"}


def _focus(it):
    """Where the people are, as seen after turning the picture."""
    x, y = it.get("fx"), it.get("fy")
    if x is None or y is None:
        return None, None
    return {90: (1 - y, x), 270: (y, 1 - x), 180: (1 - x, 1 - y)}.get(it.get("turn") or 0, (x, y))


def _fills(o, w, h, W, H):
    """Crop to fill the screen, or show everything over a blurred copy when a crop would lose too much."""
    if o.get("fit") in ("fill", "blur"):
        return o["fit"] == "fill"
    return min(w / h, W / H) / max(w / h, W / H) > 0.55


def video_frames(it, m, W, H, fps, n, o, cancelled):
    info = probe(m["path"])
    w, h = info["w"], info["h"]
    if (it.get("turn") or 0) % 180:
        w, h = h, w
    px, py = _focus(it)
    tone = TONEMAP + "," if info["hdr"] else ""
    if _fills(o, w, h, W, H):
        r = max(W / w, H / h)
        sw, sh = max(W, round(w * r / 2) * 2), max(H, round(h * r / 2) * 2)
        cx, cy = (px, py + 0.08) if px is not None else (0.5, 0.5)
        x = int(min(max(cx * sw - W / 2, 0), sw - W)) // 2 * 2
        y = int(min(max(cy * sh - H / 2, 0), sh - H)) // 2 * 2
        vf = f"scale={sw}:{sh}:flags=bicubic,{tone}crop={W}:{H}:{x}:{y}"
    else:
        r = min(W / w, H / h)
        sw, sh = round(w * r / 2) * 2, round(h * r / 2) * 2
        bw, bh = max(2, W // 8 * 2), max(2, H // 8 * 2)
        vf = (f"scale={sw}:{sh}:flags=bicubic,{tone}split[a][b];[b]scale={bw}:{bh}:force_original_aspect_ratio=increase,"
              f"crop={bw}:{bh},gblur=sigma={max(4, bw // 24)},eq=brightness=-0.12,scale={W}:{H}[c];[c][a]overlay=(W-w)/2:(H-h)/2")
    speed = "setpts=2*(PTS-STARTPTS)," if it.get("slow") else ""
    take = n / fps / (2 if it.get("slow") else 1) + 0.3
    for hw in ([["-hwaccel", "cuda"], []] if gpu_decode_available() else [[]]):
        p = subprocess.Popen([FFMPEG, "-nostdin", "-v", "error", *hw, "-ss", f"{it['t']:.3f}", "-t", f"{take:.3f}", "-i", m["path"],
                              "-an", "-filter_complex", f"[0:v:0]{TURN.get(it.get('turn') or 0, '')}{speed}{vf},fps={fps},format=rgb24[v]", "-map", "[v]", "-f", "rawvideo", "-"],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=W * H * 3, creationflags=NO_WINDOW)
        k, last = 0, None
        try:
            while k < n and not cancelled():
                b = p.stdout.read(W * H * 3)
                if len(b) < W * H * 3:
                    break
                last = np.frombuffer(b, np.uint8).reshape(H, W, 3)
                yield last
                k += 1
        finally:
            p.kill(); p.wait(); p.stdout.close()
        if k:
            for _ in range(n - k):      # the file ended a little early: hold the last picture
                yield last
            return
    raise RuntimeError(f"{m['name']} could not be decoded")


def _turned(im, turn):
    code = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}.get(turn or 0)
    return im if code is None else cv2.rotate(im, code)


def photo_frames(it, m, W, H, n, o, k0):
    """A slow, smooth move across the picture, towards the people in it."""
    im = cv2.cvtColor(load_photo(m["path"], int(max(W, H) * 1.5))[0], cv2.COLOR_BGR2RGB)
    im = _turned(im, it.get("turn"))
    h, w = im.shape[:2]
    fill = _fills(o, w, h, W, H)
    if fill:
        r = max(W / w, H / h)
        back = None
    else:
        r = min(W / w, H / h)
        s = max(W / w, H / h)
        small = cv2.resize(im, None, fx=s / 8, fy=s / 8, interpolation=cv2.INTER_AREA)
        y, x = (small.shape[0] - H // 8) // 2, (small.shape[1] - W // 8) // 2
        small = cv2.GaussianBlur(small[max(0, y):max(0, y) + max(1, H // 8), max(0, x):max(0, x) + max(1, W // 8)], (0, 0), max(2, W / 200))
        back = cv2.convertScaleAbs(cv2.resize(small, (W, H), interpolation=cv2.INTER_CUBIC), alpha=0.7)
    cx, cy = _focus(it)
    if cx is None:
        cx = cy = 0.5
    inward = k0 % 2 == 0
    for k in range(n):
        p = k / max(1, n - 1)
        z = 1 + 0.075 * (p if inward else 1 - p)
        q = r * z
        # keep the focus point still on screen while zooming, and never show an edge when filling
        fx, fy = cx * w, cy * h
        x0 = (W - w * r) * (cx if fill else 0.5) + fx * r - fx * q
        y0 = (H - h * r) * (cy if fill else 0.5) + fy * r - fy * q
        if fill:
            x0, y0 = min(0, max(W - w * q, x0)), min(0, max(H - h * q, y0))
            yield cv2.warpAffine(im, np.float32([[q, 0, x0], [0, q, y0]]), (W, H), flags=cv2.INTER_LINEAR if q > 0.6 else cv2.INTER_AREA,
                                 borderMode=cv2.BORDER_REPLICATE)
        else:
            q = r * (1 + 0.03 * (p if inward else 1 - p) - 0.03)
            yield cv2.warpAffine(im, np.float32([[q, 0, (W - w * q) / 2], [0, q, (H - h * q) / 2]]), (W, H), dst=back.copy(),
                                 flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_TRANSPARENT)


class Source:
    """Decodes one shot ahead of time in its own thread."""
    def __init__(self, make, size):
        self.q, self.err, self.stop = queue.Queue(size), None, False

        def work():
            try:
                for f in make():
                    while not self.stop:
                        try:
                            self.q.put(f, timeout=0.5); break
                        except queue.Full:
                            pass
                    if self.stop:
                        return
            except Exception as e:
                self.err = e
            self.q.put(None) if not self.stop else None
        threading.Thread(target=work, daemon=True).start()

    def next(self):
        return self.q.get(timeout=120)


# ---------- lettering ----------
def _font(size, bold=True):
    for p in ([r"C:\Windows\Fonts\segoeuib.ttf", r"C:\Windows\Fonts\arialbd.ttf"] if bold else [r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\arial.ttf"]) + [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]:
        if os.path.exists(p):
            return ImageFont.truetype(p, size, layout_engine=ImageFont.Layout.RAQM if features.check("raqm") else ImageFont.Layout.BASIC)
    return ImageFont.load_default(size)


def lettering(W, H, big, small, corner=False):
    """Text as an RGB picture and a mask, with a soft shadow so it reads on any background."""
    mask = Image.new("L", (W, H))
    d = ImageDraw.Draw(mask)
    u = min(W, H)
    size = int(u * (0.055 if corner else 0.115))
    while size > 12 and max(d.textlength(l, _font(size)) for l in big.split("\n")) > W * 0.84:
        if not corner and " " in big and "\n" not in big and size < u * 0.085:
            words = big.split()
            cut = min(range(1, len(words)), key=lambda i: abs(len(" ".join(words[:i])) - len(" ".join(words[i:]))))
            big, size = " ".join(words[:cut]) + "\n" + " ".join(words[cut:]), int(u * 0.115)
        size = int(size * 0.94)
    f, g = _font(size), _font(max(12, int(size * (0.62 if corner else 0.36))), False)
    x = int(W * 0.07) if corner else W // 2
    lines = big.split("\n")
    gap = int(size * 1.12)
    total = gap * len(lines) + (int(size * 0.62) if small else 0)
    # phone apps cover the bottom of vertical videos with their buttons
    y = int(H * (0.72 if H > W else 0.86)) - total if corner else (H - total) // 2
    for l in lines:
        d.text((x, y), l, 255, f, anchor="la" if corner else "ma")
        y += gap
    if small:
        d.text((x, y + int(size * 0.06)), small, 235, g, anchor="la" if corner else "ma")
    m = np.asarray(mask)
    s = u / 1080
    shadow = np.clip(cv2.GaussianBlur(m, (0, 0), 14 * s + 1).astype(np.float32) * 1.1, 0, 170).astype(np.uint8)
    box = cv2.boundingRect(cv2.threshold(shadow, 1, 255, cv2.THRESH_BINARY)[1])
    x, y, w, h = box
    return (box, m[y:y + h, x:x + w].astype(np.float32)[..., None] / 255, shadow[y:y + h, x:x + w].astype(np.float32)[..., None] / 255)


def write_on(frame, text, a):
    (x, y, w, h), m, s = text
    p = frame[y:y + h, x:x + w].astype(np.float32)
    p *= 1 - s * a
    p += (255 - p) * m * a
    frame[y:y + h, x:x + w] = np.clip(p, 0, 255).astype(np.uint8)


# ---------- sound ----------
def _audio(path, start=0.0, dur=None):
    r = subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-ss", f"{start:.3f}", *(["-t", f"{dur:.3f}"] if dur else []), "-i", path,
                        "-map", "0:a:0", "-ac", "2", "-ar", str(SR), "-f", "f32le", "-"], capture_output=True, creationflags=NO_WINDOW, timeout=180)
    return np.frombuffer(r.stdout[:len(r.stdout) // 8 * 8], np.float32).reshape(-1, 2).copy()


def _edge(x, a, b):
    a, b = (min(len(x) // 2, int(v * SR)) for v in (a, b))
    if a:
        x[:a] *= np.linspace(0, 1, a, dtype=np.float32)[:, None]
    if b:
        x[-b:] *= np.linspace(1, 0, b, dtype=np.float32)[:, None]
    return x


def soundtrack(items, M, o, total, path):
    n = int(total * SR)
    live, music = np.zeros((n, 2), np.float32), None
    mode = o.get("sound") or "mix"
    if o.get("music") and mode != "original":
        music = _audio(o["music"], 0, total)
        music = np.pad(music, ((0, max(0, n - len(music))), (0, 0)))[:n]
        music = _edge(music * (0.16 / max(0.02, float(np.sqrt((music ** 2).mean())))), 0.05, min(2.5, total / 4))
    if mode != "music" or music is None:
        at = 0.0
        for it in items:
            m = M[it["media"]]
            if m["kind"] == "video" and not it.get("slow"):
                x = _audio(m["path"], it["t"], it["dur"] + 0.25)
                if len(x):
                    level = float(np.sqrt((x ** 2).mean()))
                    x = _edge(x * min(4.0, 0.13 / max(0.01, level)), 0.12, 0.25)      # even out loud and quiet places
                    a = int(at * SR)
                    x = x[:n - a]
                    live[a:a + len(x)] += x
            at += it["dur"]
    if music is not None and mode != "music":
        # the music steps back while there is real sound to hear
        env = np.sqrt(np.maximum(0, cv2.blur((live ** 2).mean(1)[:, None], (1, SR // 3)))).ravel()
        music *= (1 - 0.35 * np.clip(env / 0.1, 0, 1))[:, None]
        live *= 0.45
    mix = live + (music if music is not None else 0)
    peak = float(np.abs(mix).max()) if n else 0
    if peak > 0.98:
        mix *= 0.98 / peak
    with wave.open(str(path), "wb") as f:
        f.setnchannels(2); f.setsampwidth(2); f.setframerate(SR)
        f.writeframes((mix * 32767).astype("<i2").tobytes())
    return peak > 0.001


# ---------- rendering ----------
def dates(items):
    a, b = (datetime.fromtimestamp(items[k]["when"]) for k in (0, -1))
    f = lambda d, y=True: f"{d.day} {d:%B}" + (f" {d.year}" if y else "")
    if a.date() == b.date():
        return f(a)
    return f"{a.day} – {f(b)}" if (a.month, a.year) == (b.month, b.year) else f"{f(a, a.year != b.year)} – {f(b)}"


def render(job, hid, draft):
    h = db.one("SELECT * FROM highlights WHERE id=?", (hid,))
    o, items = json.loads(h["opts"]), json.loads(h["items"])
    M = {m["id"]: m for m in db.q(f"SELECT * FROM media WHERE id IN ({','.join(str(int(i['media'])) for i in items) or 0})")}
    gone = [i for i in items if i["media"] not in M or not os.path.exists(M[i["media"]]["path"])]
    for i in gone:
        job.problem(M[i["media"]]["name"] if i["media"] in M else "One shot", "Left out of the video, because the file is no longer in the library folder")
    items = [i for i in items if i not in gone]
    if not items:
        raise ValueError("None of the shots are available")
    W, H = canvas(o, draft)
    fps = 30 if draft else int(o.get("fps") or 30)
    cuts = [round(sum(i["dur"] for i in items[:k]) * fps) for k in range(len(items) + 1)]
    total = cuts[-1]
    fade = int(fps * 0.35) if o.get("fades", True) else 0
    folder = DRAFTS if draft else OUT
    folder.mkdir(parents=True, exist_ok=True)
    (OUT / MARKER).touch() if not draft else None
    if draft:
        out = DRAFTS / f"{hid}.mp4"
    else:
        stem, k = safe(h["name"].replace(":", " -"))[:80], 1
        while (out := OUT / (stem + (f" ({k})" if k > 1 else "") + ".mp4")).exists():
            k += 1
    tmp, wav = (out.with_name(f"{out.stem}.tripsorter{x}") for x in (".part", ".wav"))      # the user may keep music with the video's name here
    job.phase = "Mixing the sound"
    sound = soundtrack(items, M, o, total / fps, wav)
    job.result["unit"] = "frames"
    job.begin("Preview" if draft else "Making the video", total, total)

    title = lettering(W, H, o["title"].strip()[:60], dates(items) if o.get("dates", True) else "") if (o.get("title") or "").strip() else None
    labels, day0, last = {}, datetime.fromtimestamp(items[0]["when"]).toordinal(), None
    first = db.one("SELECT MIN(taken) t FROM media WHERE missing=0 AND status='done'")["t"]
    if first and 0 <= day0 - datetime.fromtimestamp(first).toordinal() < 60:     # count from the first day of the trip
        day0 = datetime.fromtimestamp(first).toordinal()
    for k, it in enumerate(items):
        d = datetime.fromtimestamp(it["when"])
        if o.get("days") and d.toordinal() != last and not (k == 0 and title):
            labels[k] = lettering(W, H, f"Day {d.toordinal() - day0 + 1}", f"{d:%A}, {d.day} {d:%B}", True)
        last = d.toordinal()

    def source(k):
        it, m = items[k], M[items[k]["media"]]
        n = cuts[k + 1] - cuts[k] + (fade if k + 1 < len(items) else 0)
        make = (lambda: video_frames(it, m, W, H, fps, n, o, job.cancelled)) if m["kind"] == "video" else (lambda: photo_frames(it, m, W, H, n, o, k))
        return Source(make, max(8, int(400e6 / (W * H * 3))))

    lane = "gpu" if gpu_encoder("h264") else "cpu"
    enc = encoder_args("h264", lane, "balanced", False)
    if draft and lane == "cpu":
        enc[enc.index("-preset") + 1] = "veryfast"
    # what YouTube and Instagram recommend: more only makes the upload longer
    rate = ("45M", "60M") if H * W > 4e6 else ("14M", "20M") if fps > 30 else ("10M", "16M")
    err = []
    p = subprocess.Popen([FFMPEG, "-nostdin", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(fps), "-i", "-",
                          "-i", str(wav), "-map", "0:v", *(["-map", "1:a", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-ar", "48000", "-c:a", "aac", "-b:a", "192k"] if sound else []),
                          "-vf", "scale=out_color_matrix=bt709:out_range=tv", *enc, "-g", str(fps * 2), "-maxrate", rate[0], "-bufsize", rate[1],
                          "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-movflags", "+faststart", "-f", "mp4", str(tmp)],
                         stdin=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
    t = threading.Thread(target=lambda: err.extend(p.stderr), daemon=True)
    t.start()
    ahead, open_, bad = 3, {}, []
    try:
        tail = None
        for k in range(len(items)):
            for j in range(k, min(len(items), k + ahead)):
                if j not in open_:
                    open_[j] = source(j)
            s, n = open_[k], cuts[k + 1] - cuts[k]
            job.note(1, M[items[k]["media"]]["name"], cuts[k] / total)
            lastf = None
            nxt = []
            for f in range(n + (fade if k + 1 < len(items) else 0)):
                if job.cancelled():
                    return
                im = s.next() if s else None
                if im is None:
                    if s and s.err and f == 0:
                        bad.append(M[items[k]["media"]]["name"]); job.problem(M[items[k]["media"]]["name"], s.err)
                    s = None
                    im = lastf if lastf is not None else np.zeros((H, W, 3), np.uint8)
                lastf = im
                if f >= n:
                    nxt.append(im)
                    continue
                i = cuts[k] + f
                if tail and f < len(tail):
                    a = (f + 1) / (len(tail) + 1)
                    a = a * a * (3 - 2 * a)
                    im = cv2.addWeighted(im, a, tail[f], 1 - a, 0)
                im = im.copy() if im.base is not None or not im.flags.writeable or im is lastf else im
                sec = i / fps
                if title and sec < 3.4:
                    write_on(im, title, min(1, sec / 0.5) * min(1, max(0, (3.4 - sec) / 0.6)))
                if k in labels:
                    ls = f / fps
                    end = min(2.2, n / fps)
                    if ls < end:
                        write_on(im, labels[k], min(1, ls / 0.3) * min(1, max(0, (end - ls) / 0.35)))
                edge = min(1, (i + 1) / (fps * 0.4), (total - i) / (fps * 0.9))
                if edge < 1:
                    im = cv2.convertScaleAbs(im, alpha=edge)
                p.stdin.write(im.tobytes() if not im.flags.c_contiguous else memoryview(im).cast("B"))
                if i % 5 == 0:
                    job.done, job.weight_done = i, i
            tail = nxt
            open_.pop(k).stop = True
        p.stdin.close()
        p.wait(); t.join(3)
        if p.returncode:
            raise RuntimeError("Encoding failed: " + b" ".join(err).decode("utf8", "replace")[-250:])
        os.replace(tmp, out)
        job.done = job.weight_done = total
    except (BrokenPipeError, OSError) as e:
        p.kill(); t.join(3)
        raise RuntimeError("Encoding failed: " + (b" ".join(err).decode("utf8", "replace")[-250:] or str(e)))
    finally:
        for s in open_.values():
            s.stop = True
        if p.poll() is None:
            p.kill(); p.wait()
        for f in (tmp, wav):
            Path(f).unlink(missing_ok=True)
    if not draft:
        db.run("UPDATE highlights SET file=? WHERE id=?", (str(out), hid))
    job.result.update(id=hid, draft=draft, file=str(out), after=out.stat().st_size, dest=str(OUT) if not draft else None)
    job.phase = "Finished"


def still(m, t, turn=0, side=480):
    """A small, true-colour picture of one moment for the storyboard."""
    if m["kind"] == "photo":
        return _turned(cv2.cvtColor(load_photo(m["path"], side)[0], cv2.COLOR_BGR2RGB), turn)
    i = probe(m["path"])
    r = side / max(i["w"], i["h"])
    w, h = int(i["w"] * r) // 2 * 2, int(i["h"] * r) // 2 * 2
    b = subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-ss", f"{t:.2f}", "-i", m["path"], "-map", "0:v:0", "-frames:v", "1", "-vf",
                        f"scale={w}:{h}{',' + TONEMAP if i['hdr'] else ''},format=rgb24", "-f", "rawvideo", "-"], capture_output=True, creationflags=NO_WINDOW, timeout=60).stdout
    if len(b) < w * h * 3:
        raise ValueError("That moment could not be read")
    return _turned(np.frombuffer(b[:w * h * 3], np.uint8).reshape(h, w, 3), turn)
