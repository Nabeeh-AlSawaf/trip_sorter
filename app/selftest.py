"""Checks what this PC can really do. Exit code 3 means the AI is not running on the GPU."""
import sys, time
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import engine, export, media
from config import ROOT

ok = lambda b: "OK  " if b else "NO  "
log = open(ROOT / "hardware-check.txt", "w", encoding="utf8")


def say(*a):
    print(*a, flush=True)
    print(*a, file=log, flush=True)


try:
    e = engine.Engine()
    e.warm_up()
    img = np.random.default_rng(0).integers(0, 255, (1080, 1920, 3), np.uint8)
    e.faces(img); e.objects(img); e.faces(img); e.objects(img)
    t = time.time()
    with ThreadPoolExecutor(12) as ex:
        list(ex.map(lambda _: (e.faces(img), e.objects(img)), range(120 if e.device != "CPU" else 8)))
    fps = (120 if e.device != "CPU" else 8) / (time.time() - t)
    gpu = e.device in ("CUDA", "Dml")
    say(f"  {ok(gpu)} AI runs on {e.device}, about {fps:.0f} frames per second")
except Exception as x:
    gpu = False
    say("  NO   AI models failed:", str(x)[:300])
if "--ai-only" not in sys.argv:
    say(f"  {ok(media.gpu_decode_available())} GPU video decoding")
    for c in export.ENC:
        say(f"  {ok(export.gpu_encoder(c))} GPU video encoding: {c.upper()}")
sys.exit(0 if gpu else 3)
