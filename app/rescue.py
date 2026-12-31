"""Checks the library file before anything opens it, and puts the newest good backup in its place if it is damaged.

Must not import db: that opens the file. backup.py shares the helpers for reading library files."""
import os, re, shutil, sqlite3, time
from contextlib import closing
from datetime import datetime
from config import DATA

DIR, LIVE = DATA / "backups", DATA / "library.db"
NAME = re.compile(r"library-(\d{4}-\d\d-\d\d_\d{4})(?:-(\d+))?(-before-restore)?\.db")
READY = DATA / "library.restoring"      # a checked copy, one rename away from being the library
DAMAGE = (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)
used = None         # the backup that was put in place during this start


def open_file(path):
    if not path.is_file():      # connecting would create it
        raise ValueError("That backup is no longer there")
    c = sqlite3.connect(path, timeout=20)
    c.execute("PRAGMA query_only=1")
    return c


def count(c):
    return {"people": c.execute("SELECT COUNT(*) FROM people").fetchone()[0],
            "faces": c.execute("SELECT COUNT(*) FROM tracks WHERE source='user' AND person_id IS NOT NULL").fetchone()[0]}


def check(c):
    """Raises if the file is not a sound TripSorter library."""
    bad = "This backup is damaged and cannot be used"
    try:
        if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError(bad)
        have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"media", "people", "tracks", "roots"} <= have:
            raise ValueError("This file is not a TripSorter backup")
        return count(c)
    except sqlite3.Error:
        raise ValueError(bad) from None


def files(folder):
    """Newest first."""
    out = []
    for p in folder.glob("library-*.db"):
        if m := NAME.fullmatch(p.name):
            try:
                s = p.stat()
                out.append({"name": p.name, "path": p, "time": datetime.strptime(m[1], "%Y-%m-%d_%H%M").timestamp(),
                            "before": bool(m[3]), "size": s.st_size, "saved": s.st_mtime})
            except (ValueError, OSError):
                pass
    return sorted(out, key=lambda f: (f["time"], f["saved"]), reverse=True)


def made(f):
    """When a copy was made. The name only has minutes, the file's own time can be lost when it is moved around."""
    return f["saved"] if abs(f["saved"] - f["time"]) < 7300 else f["time"] + 60


def _sides():
    return [LIVE.with_name(LIVE.name + x) for x in ("-wal", "-shm")]


def state(limit=2.0):
    """'ok', 'empty' or 'damaged'. A locked file, a full disk or missing rights are errors of their own and are raised.
    Leaves the library and its log exactly as they are. Never takes much longer than the limit, however large the file."""
    if not LIVE.stat().st_size:
        return "empty"
    new = [p for p in _sides() if not p.exists()]
    try:
        with closing(sqlite3.connect(LIVE, timeout=10)) as c:
            c.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)       # closing must not write the log into a damaged file
            c.execute("PRAGMA query_only=1")
            if not c.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0]:
                return "empty"
            end = time.monotonic() + limit
            c.set_progress_handler(lambda: time.monotonic() > end, 2000)
            return "ok" if c.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok" else "damaged"
    except sqlite3.DatabaseError as e:
        code = getattr(e, "sqlite_errorcode", 0) & 0xFF
        if code == sqlite3.SQLITE_INTERRUPT:      # a large file: what was read in time is fine
            return "ok"
        if code in DAMAGE:
            return "damaged"
        raise
    finally:
        for p in new:       # made by looking, with nothing in them
            try:
                if p.name.endswith("-shm") or not p.stat().st_size:
                    p.unlink()
            except OSError:
                pass


def newest():
    """The newest backup that passes its own check, with what it holds."""
    for f in files(DIR):
        try:
            with closing(open_file(f["path"])) as c:
                return {**f, **check(c)}
        except (sqlite3.Error, ValueError, OSError):
            continue


def put(f):
    """Prepare the copy first. Only then move the damaged files away, together, and back again if any step fails."""
    if shutil.disk_usage(DATA).free < f["size"] + 50e6:
        raise RuntimeError("There is not enough space on the drive to put the backup in place. Nothing was changed.")
    part = DATA / "library.copying"
    try:
        shutil.copyfile(f["path"], part)
        with open(part, "rb+") as h:
            os.fsync(h.fileno())
        with closing(open_file(part)) as c:
            check(c)
        os.replace(part, READY)
    finally:
        part.unlink(missing_ok=True)
    away = DATA / "damaged" / time.strftime("%Y-%m-%d_%H%M%S")
    away.mkdir(parents=True)
    moved = []
    try:
        for p in (*_sides(), LIVE):       # the library last: while it is there, a cut in the power only means asking again
            if p.exists():
                os.rename(p, away / p.name)
                moved.append(p)
        os.rename(READY, LIVE)
    except OSError as e:
        for p in reversed(moved):
            os.rename(away / p.name, p)
        away.rmdir()
        READY.unlink(missing_ok=True)
        raise RuntimeError(f"The damaged library could not be moved away, so nothing was changed. Restart the PC and try again. ({e})") from e
    return away


def run(ask):
    """ask(text) -> bool. Returns False if the user does not want the backup. Raises RuntimeError if there is none."""
    global used
    if not LIVE.exists():
        if READY.exists():      # the power went out right before the last step
            os.rename(READY, LIVE)
        return True
    s = state()
    if s == "ok":
        return True
    f = newest()
    if not f:
        if s == "empty":        # a first start that was cut short: nothing to lose
            return True
        raise RuntimeError("The library file is damaged and there is no usable backup. Nothing was changed. "
                           f"Keep the folder {DATA} as it is, and ask for help before you delete anything.")
    n = lambda k, one, many: f"{f[k]:,} {one if f[k] == 1 else many}"
    if not ask(f"The TripSorter library is {'empty' if s == 'empty' else 'damaged'} and cannot be used.\n\n"
               f"The newest good backup is from {datetime.fromtimestamp(f['time']):%d %B %Y, %H:%M}. It has "
               f"{n('people', 'person', 'people')} and {n('faces', 'confirmed face', 'confirmed faces')}.\n\n"
               "Use this backup? What you decided after that time is missing from it. The damaged library is kept in the folder "
               f"{DATA / 'damaged'}. Your photos and videos are not affected."):
        return False
    print("Damaged library moved to", put(f), "and replaced by", f["name"], flush=True)
    used = f
    return True
