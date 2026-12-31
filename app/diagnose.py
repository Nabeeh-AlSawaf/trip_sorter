"""Measures each AI network and the video decoder on their own. Writes diagnose.txt."""
import json, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import numpy as np
from config import FFMPEG, NO_WINDOW, ROOT, free_vram

NETS = {"det640": ("det_10g.onnx", (1, 3, 640, 640)), "det1280": ("det_10g.onnx", (1, 3, 1280, 1280)),
        "rec8": ("w600k_r50.onnx", (8, 3, 112, 112)), "yolox": ("yolox_m.onnx", (1, 3, 640, 640))}
CONFIGS = {"heur-small": ("HEURISTIC", "0"), "heur-max": ("HEURISTIC", "1"),
           "default-small": ("DEFAULT", "0"), "exhaustive-max": ("EXHAUSTIVE", "1")}


def child(net, cfg):
    import engine, onnxruntime as ort
    f, shape = NETS[net]
    algo, ws = CONFIGS[cfg]
    v0 = free_vram(); t = time.time()
    s = ort.InferenceSession(str(engine.MODELS / f), providers=[("CUDAExecutionProvider", {
        "cudnn_conv_algo_search": algo, "cudnn_conv_use_max_workspace": ws, "arena_extend_strategy": "kSameAsRequested"}), "CPUExecutionProvider"])
    load = time.time() - t
    x = np.random.default_rng(0).random(shape, np.float32)
    ms = []
    for _ in range(12):
        t = time.time(); s.run(None, {s.get_inputs()[0].name: x}); ms.append(round(1000 * (time.time() - t), 1))
    print("RESULT " + json.dumps({"load_s": round(load, 1), "first_ms": ms[0], "second_ms": ms[1], "median_ms": sorted(ms[2:])[5],
                                  "vram_gb": round(v0 - free_vram(), 2), "ep": s.get_providers()[0]}))


if len(sys.argv) > 2:
    child(*sys.argv[1:3]); sys.exit()

out = open(ROOT / "diagnose.txt", "w", encoding="utf8")


def say(*a):
    print(*a, flush=True); print(*a, file=out, flush=True)


say("free video memory", round(free_vram(), 2), "GB")
for cfg in CONFIGS:
    for net in NETS:
        try:
            r = subprocess.run([sys.executable, __file__, net, cfg], capture_output=True, text=True, timeout=60)
            line = [l for l in r.stdout.splitlines() if l.startswith("RESULT")]
            say(cfg, net, line[0][7:] if line else "FAILED " + (r.stderr or r.stdout)[-300:])
        except subprocess.TimeoutExpired:
            say(cfg, net, "over 60 s")
import db, media
rows = db.q("SELECT path,size FROM media WHERE kind='video' ORDER BY size")
for p in [rows[len(rows) // 2]["path"], rows[-1]["path"]]:
    i = media.probe(p)
    say("video", i["codec"], i["w"], i["h"], round(i["fps"], 1), "fps", round(i["duration"]), "s", "hdr" if i["hdr"] else "", "10-bit" if i["ten_bit"] else "")
    r = min(1, 1280 / max(i["cw"], i["ch"])); w, h = (int(x * r) // 2 * 2 for x in (i["cw"], i["ch"]))
    for name, pre, vf in [("gpu", ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda", "-noautorotate"], f"fps=2,scale_cuda={w}:{h}:format=nv12,hwdownload,format=nv12,format=bgr24"),
                          ("gpu-decode cpu-scale", ["-hwaccel", "cuda", "-noautorotate"], f"fps=2,scale={w}:{h},format=bgr24"),
                          ("cpu", ["-noautorotate"], f"fps=2,scale={w}:{h},format=bgr24")]:
        v0 = free_vram(); t = time.time()
        q = subprocess.Popen([FFMPEG, "-nostdin", "-v", "error", *pre, "-t", "20", "-i", p, "-map", "0:v:0", "-vf", vf, "-f", "null", "-"], stderr=subprocess.PIPE, creationflags=NO_WINDOW)
        low = v0
        while q.poll() is None and time.time() - t < 60:
            low = min(low, free_vram())
        if q.poll() is None:
            q.kill(); say(" ", name, "over 60 s"); continue
        say(" ", name, round(time.time() - t, 1), "s for", min(20, round(i["duration"])), "s of video,", round(v0 - low, 2), "GB", q.stderr.read().decode("utf8", "replace")[-200:])
say("DONE")
