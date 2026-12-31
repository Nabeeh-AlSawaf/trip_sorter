"""Reading photos and videos: metadata, decoding, thumbnails."""
import json, os, re, subprocess, threading
from collections import deque
from datetime import datetime
import cv2, numpy as np
from PIL import Image, ImageOps, ImageCms
import io
import pillow_heif
from config import FFMPEG, FFPROBE, NO_WINDOW

pillow_heif.register_heif_opener()
Image.MAX_IMAGE_PIXELS = 500_000_000  # phones shoot 200 MP

PHOTO = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".avif", ".bmp", ".tif", ".tiff", ".gif", ".dng"}
VIDEO = {".mp4", ".mov", ".m4v", ".3gp", ".mkv", ".webm", ".avi", ".mts", ".m2ts", ".ts"}


def kind_of(name):
    e = os.path.splitext(name)[1].lower()
    return "photo" if e in PHOTO else "video" if e in VIDEO else None


def open_photo(path):
    if path.lower().endswith(".dng"):
        import rawpy
        with rawpy.imread(path) as r:
            im = Image.fromarray(r.postprocess(use_camera_wb=True))
        try:
            with Image.open(path) as t:
                exif = t.getexif()
                exif[0x0112] = 1
                im.info["exif"] = exif.tobytes()
        except Exception:
            pass
        return im
    return Image.open(path)


def to_srgb(im):
    icc = im.info.get("icc_profile")
    if im.mode not in ("RGB", "L"):
        im = im.convert("RGB")
    if icc:
        try:
            im = ImageCms.profileToProfile(im, ImageCms.ImageCmsProfile(io.BytesIO(icc)),
                                           ImageCms.createProfile("sRGB"), outputMode="RGB")
        except Exception:
            pass
    return im.convert("RGB")


def load_photo(path, max_side=2560):
    """Upright sRGB BGR array plus metadata."""
    with open_photo(path) as im:
        meta = photo_meta(im)
        w, h = im.size
        if im.getexif().get(0x0112) in (5, 6, 7, 8):
            w, h = h, w
        meta.update(w=w, h=h)
        if im.format == "JPEG":
            im.draft("RGB", (max_side, max_side))
        im = ImageOps.exif_transpose(im)
        im.thumbnail((max_side, max_side), Image.LANCZOS)
        return cv2.cvtColor(np.asarray(to_srgb(im)), cv2.COLOR_RGB2BGR), meta


def photo_meta(im):
    out = {}
    try:
        ex = im.getexif()
        sub, gps = ex.get_ifd(0x8769), ex.get_ifd(0x8825)
        d = sub.get(0x9003) or ex.get(0x0132)
        if d:
            out["taken"] = datetime.strptime(str(d)[:19], "%Y:%m:%d %H:%M:%S").timestamp()
        if gps.get(2) and gps.get(4):
            dms = lambda v: float(v[0]) + float(v[1]) / 60 + float(v[2]) / 3600
            lat, lon = dms(gps[2]), dms(gps[4])
            if (lat or lon) and lat == lat and lon == lon:
                out["lat"] = -lat if gps.get(1) == "S" else lat
                out["lon"] = -lon if gps.get(3) == "W" else lon
    except Exception:
        pass
    return out


def taken_from_name(name):
    """Phones name files by the local time of the trip. Photo and video metadata disagree by the time zone."""
    m = re.match(r"(?:[A-Za-z]+[_-])?(20\d{6})[_-](\d{6})", name)
    try:
        return datetime.strptime(m[1] + m[2], "%Y%m%d%H%M%S").timestamp() if m else None
    except ValueError:
        return None


def _ratio(s):
    try:
        a, b = s.split("/")
        return float(a) / float(b)
    except Exception:
        return 0.0


def probe(path):
    r = subprocess.run([FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path],
                       capture_output=True, creationflags=NO_WINDOW, timeout=120)
    try:
        j = json.loads(r.stdout or b"{}")
        s = next(s for s in j["streams"] if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic"))
    except (StopIteration, KeyError, ValueError):
        raise ValueError("Not a readable video" + (": " + r.stderr.decode("utf8", "replace").strip()[-200:] if r.stderr else ""))
    rot = 0
    for sd in s.get("side_data_list", []):
        rot = int(sd.get("rotation", rot) or 0)
    if not rot:
        rot = -int(s.get("tags", {}).get("rotate", 0) or 0)
    rot %= 360
    w, h = int(s["width"]), int(s["height"])
    fmt = j.get("format", {})
    out = {"cw": w, "ch": h, "rot": rot, "w": h if rot in (90, 270) else w, "h": w if rot in (90, 270) else h,
           "duration": float(s.get("duration") or fmt.get("duration") or 0),
           "fps": _ratio(s.get("avg_frame_rate", "")) or _ratio(s.get("r_frame_rate", "")),
           "codec": s.get("codec_name"), "hdr": int(s.get("color_transfer") in ("smpte2084", "arib-std-b67")),
           "ten_bit": any(x in (s.get("pix_fmt") or "") for x in ("p10", "p010", "p12")),
           "trc": s.get("color_transfer"), "audio": any(x["codec_type"] == "audio" for x in j["streams"])}
    tags = {**fmt.get("tags", {}), **s.get("tags", {})}
    try:
        t = datetime.fromisoformat(tags["creation_time"].replace("Z", "+00:00")).timestamp()
        if t > 0:
            out["taken"] = t
    except Exception:
        pass
    loc = tags.get("location") or tags.get("com.apple.quicktime.location.ISO6709")
    if loc:
        m = re.match(r"([+-][\d.]+)([+-][\d.]+)", loc)
        if m and any(float(x) for x in m.groups()):
            out["lat"], out["lon"] = map(float, m.groups())
    return out


hw_decode = {"on": None}


def gpu_decode_available():
    if hw_decode["on"] is None:
        r = subprocess.run([FFMPEG, "-v", "error", "-init_hw_device", "cuda", "-f", "lavfi", "-i", "nullsrc=s=64x64",
                            "-frames:v", "1", "-f", "null", "-"], capture_output=True, creationflags=NO_WINDOW)
        hw_decode["on"] = r.returncode == 0
    return hw_decode["on"]


ROT = {90: cv2.ROTATE_90_COUNTERCLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_CLOCKWISE}


def frames(path, info, fps, max_side=1280, cancelled=lambda: False, gpu=True, keyframes=False):
    """Yield (time, upright BGR frame), decoded on the GPU when possible."""
    r = min(1, max_side / max(info["cw"], info["ch"]))
    w, h = (max(2, int(x * r) // 2 * 2) for x in (info["cw"], info["ch"]))
    cpu = [["-noautorotate", "-threads", "4"], f"fps={fps},scale={w}:{h}:flags=area,format=bgr24"]
    tries = [cpu]
    if gpu and gpu_decode_available():
        tries.insert(0, [["-hwaccel", "cuda", "-hwaccel_output_format", "cuda", "-noautorotate"],
                         f"fps={fps},scale_cuda={w}:{h}:format=nv12,hwdownload,format=nv12,format=bgr24"])
    if keyframes:      # about one frame a second in phone video, for a fraction of the work
        for t in tries:
            t[0] = ["-skip_frame", "nokey", *t[0]]
    n, err = 0, deque(maxlen=20)
    for pre, vf in tries:
        p = subprocess.Popen([FFMPEG, "-nostdin", "-v", "error", *pre, "-i", path, "-map", "0:v:0", "-an", "-sn",
                              "-vf", vf, "-f", "rawvideo", "-"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             bufsize=w * h * 3, creationflags=NO_WINDOW)
        t = threading.Thread(target=lambda: err.extend(p.stderr), daemon=True)
        t.start()
        n = 0
        try:
            while not cancelled():
                buf = p.stdout.read(w * h * 3)
                if len(buf) < w * h * 3:
                    break
                f = np.frombuffer(buf, np.uint8).reshape(h, w, 3)
                yield n / fps, cv2.rotate(f, ROT[info["rot"]]) if info["rot"] in ROT else f
                n += 1
        finally:
            p.kill(); p.wait()
            t.join(2)
            p.stdout.close()
        if n or cancelled():
            return
    raise ValueError("No frames could be decoded: " + b" ".join(err).decode("utf8", "replace")[-200:])


def save_jpg(path, img, side, q=82):
    h, w = img.shape[:2]
    r = min(1, side / max(h, w))
    if r < 1:
        img = cv2.resize(img, (max(1, round(w * r)), max(1, round(h * r))), interpolation=cv2.INTER_AREA)
    ok, b = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, q])
    with open(path, "wb") as f:  # cv2.imwrite cannot handle non-English Windows paths
        f.write(b.tobytes())
