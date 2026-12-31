"""Paths, settings and small shared helpers."""
import json, os, shutil, subprocess, threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("TRIPSORTER_DATA", ROOT / "data"))
MODELS = Path(os.environ.get("TRIPSORTER_MODELS", ROOT / "models"))
THUMBS, FACES, PREVIEWS = DATA / "thumbs", DATA / "faces", DATA / "previews"
for d in (THUMBS, FACES, PREVIEWS):
    d.mkdir(parents=True, exist_ok=True)

MARKER = ".tripsorter-output"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CPU = os.cpu_count() or 4


def _tool(name):
    local = ROOT / "ffmpeg" / "bin" / f"{name}.exe"
    return str(local) if local.exists() else (shutil.which(name) or name)


FFMPEG, FFPROBE = _tool("ffmpeg"), _tool("ffprobe")

DEFAULTS = {
    "power": "smart",          # max | smart | balanced
    "headroom": 20,            # percent of the PC left free in smart and balanced
    "sample_fps": 2.0,         # video frames analysed per second
    "thorough": True,          # second high-resolution face pass for distant faces
    "match_threshold": 0.38,   # face similarity needed to recognise someone
    "cameo_pct": 15,           # below this share of a video, people are only a cameo
    "bridge_s": 3.0,           # gaps shorter than this count as continuous presence
    "body_follow_s": 10.0,     # keep following a turned-away person this long after a face
    "backup_dir": "",          # a folder on another drive that gets a second copy of every backup
}
_lock = threading.Lock()
_file = DATA / "settings.json"


def settings():
    with _lock:
        try:
            saved = json.loads(_file.read_text("utf8"))
        except (OSError, ValueError):
            saved = {}
    return {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}}


def save_settings(new, backup_dir=None):
    cur = settings()
    if backup_dir is not None:
        cur["backup_dir"] = str(backup_dir)
    limits = {"sample_fps": (0.5, 10), "match_threshold": (0.25, 0.7), "cameo_pct": (0, 100), "headroom": (5, 60),
              "bridge_s": (0, 15), "body_follow_s": (0, 60)}
    for k, v in new.items():
        if k in limits:
            cur[k] = min(max(float(v), limits[k][0]), limits[k][1])
        elif k == "thorough":
            cur[k] = bool(v)
        elif k == "power" and v in ("max", "smart", "balanced"):
            cur[k] = v
    with _lock:
        _file.write_text(json.dumps(cur, indent=1), "utf8")
    return cur


def extras():
    """The two models behind Best of, highlight videos and search. Everything else works without them."""
    return {"rate": (MODELS / "clip_b32.onnx").exists(), "search": (MODELS / "clip_text.onnx").exists(), "folder": str(MODELS)}


def free_vram():
    """Free video memory in GB, or None without an NVIDIA card."""
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=10, creationflags=NO_WINDOW)
        return float(r.stdout.split()[0]) / 1024
    except Exception:
        return None


def video_slots():
    """Each 4K decoder needs about 1.1 GB of video memory. Overfilling it makes everything crawl, so fit to what is free."""
    n, free = workers()["videos"], free_vram()
    spare = 1.5 if settings()["power"] == "max" else 3.0
    return n if free is None else max(1, min(n, int((free - spare) / 1.1)))


def workers():
    """How many things run at once. 'max' is sized to keep CPU, NVDEC and CUDA all busy."""
    power = settings()["power"]
    if power == "smart":
        return {"photos": max(1, CPU // 3), "videos": max(1, min(4, CPU // 4)), "cpu_videos": 0,
                "nvenc": 3, "cpu_encode": 1, "images": max(1, CPU // 3)}
    if power == "max":
        return {"photos": max(2, CPU), "videos": max(2, min(6, CPU // 2)), "cpu_videos": max(0, CPU // 8 - 1),
                "nvenc": 6, "cpu_encode": max(1, CPU // 12), "images": max(2, CPU)}
    return {"photos": max(1, CPU // 3), "videos": max(1, min(3, CPU // 4)), "cpu_videos": 0,
            "nvenc": 2, "cpu_encode": 1, "images": max(1, CPU // 3)}
