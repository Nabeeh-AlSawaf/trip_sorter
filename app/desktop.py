"""Quit, and the desktop icon."""
import os, subprocess, sys, threading, time
from fastapi import APIRouter, Body
import jobs, launcher, people
from config import NO_WINDOW, ROOT

router = APIRouter()


def _running():
    return [j for j in list(jobs.jobs.values()) if j.state == "running"]


def _shut():
    end = time.time() + 60
    while (left := _running()) and time.time() < end:
        for j in left:
            j.cancel()
        time.sleep(0.2)
    try:
        if people._timer and not left:      # answers given in the last seconds still wait for matching
            people.refresh()
    finally:
        launcher.stop()


@router.post("/api/quit")
def quit_app(b: dict = Body()):
    busy = _running()
    if busy and not b.get("force"):
        raise RuntimeError("Still working on: " + ", ".join(j.title for j in busy))
    threading.Thread(target=_shut, daemon=True).start()
    return {}


@router.post("/api/shortcut")
def shortcut(b: dict = Body()):
    if sys.platform != "win32":
        raise RuntimeError("The desktop icon can only be made on Windows")
    # the folder travels as an environment variable, so no letter in it can be read as part of the command
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", (ROOT / "app" / "shortcut.ps1").read_text("ascii")],
                       env={**os.environ, "TRIPSORTER_ROOT": str(ROOT)}, stdin=subprocess.DEVNULL, capture_output=True, timeout=90, creationflags=NO_WINDOW)
    if r.returncode:
        raise RuntimeError("The icon could not be made. " + r.stdout.decode("utf8", "replace").strip()[-300:])
    return {}
