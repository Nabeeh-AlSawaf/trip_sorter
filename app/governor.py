"""Keeps the PC usable while TripSorter works.

CPU: TripSorter and the FFmpeg processes it starts stay off a few cores entirely and run at lower priority,
so anything the user does goes first. GPU: Windows draws the desktop with it and it cannot be prioritised,
so after each short AI step it is left idle for a moment. How long follows the measured total load, which
includes the user's own programs."""
import subprocess, sys, threading, time
import psutil
from config import CPU, NO_WINDOW, settings

gpu = threading.Lock()
state = {"rest": 0.25, "smart": True, "load": None}
_started = threading.Lock()


def next_rest(rest, load, headroom):
    """How long to idle after each step, as a multiple of the step's own length."""
    fair = headroom / (100 - headroom)
    goal = 100 - headroom
    if load > goal + 3:
        rest = max(rest, 0.05) * 1.3
    elif load < goal - 6:
        rest *= 0.85
    return min(5.0, max(fair / 2, rest))


def apply():
    """Set core use and priority for this process; FFmpeg inherits both."""
    s = settings()
    state["smart"] = s["power"] != "max"
    keep = min(CPU - 1, max(1, round(CPU * s["headroom"] / 100))) if state["smart"] and CPU > 2 else 0
    p = psutil.Process()
    try:
        p.cpu_affinity(list(range(keep, CPU)))
        if sys.platform == "win32":
            p.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS if state["smart"] else psutil.NORMAL_PRIORITY_CLASS)
    except (psutil.Error, OSError, AttributeError, ValueError) as e:
        print("Could not adjust CPU use:", e)
    return keep


def _watch():
    while True:
        time.sleep(1.5)
        if not state["smart"]:
            continue
        try:
            r = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
                               capture_output=True, text=True, timeout=10, creationflags=NO_WINDOW)
            state["load"] = float(r.stdout.split()[0])
        except Exception:
            time.sleep(10)
            continue
        state["rest"] = next_rest(state["rest"], state["load"], settings()["headroom"])


def start():
    apply()
    if _started.acquire(blocking=False):
        threading.Thread(target=_watch, daemon=True).start()


def run(fn, *a):
    """Run one GPU step, then leave the GPU free for a moment."""
    if not state["smart"]:
        return fn(*a)
    with gpu:
        t = time.perf_counter()
        out = fn(*a)
        time.sleep(min(0.1, (time.perf_counter() - t) * state["rest"]))
        return out
